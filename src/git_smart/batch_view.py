"""Render batch plans and make local selections without executing Git changes."""

import os
from collections import Counter, defaultdict

from . import batch, commit, staging, ui
from .git import SmartError, decode
from .screens import Screens
from .safety import safe_path

STATUS = {
    "review": "requires review", "blocked": "blocked", "dependency": "prerequisite unavailable",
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
        self.local_ids = set()

    def add_local_group(self, path):
        units = [unit for unit in self.snapshot.units if unit.path == path]
        key = f"local-withheld-{len(self.groups) + 1}"
        group = batch.Group(key, "Local sensitive change", tuple(unit.id for unit in units), (), False,
                            "chore: apply locally reviewed change\n", [])
        self.groups.append(group)
        self.local_ids.add(key)
        self.numbers[key] = len(self.groups)
        self.number_width = len(str(len(self.groups))) + 2
        self.by_id[key] = group
        self.units.update((unit.id, unit) for unit in units)
        self.totals[path] = len(units)
        return group

    def remaining_withheld(self):
        added = {self.units[key].path for group_id in self.local_ids for key in self.by_id[group_id].units}
        return [path for path in self.withheld if path not in added]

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

    def group_warnings(self, group, *, indent="    ", detail=False, show_single_path=False, approved=False,
                       acknowledged_only=False):
        seen_paths = set()
        include_paths = detail and (show_single_path or len(self.files(group, False)) != 1)
        for index, warning in enumerate(group.warnings):
            if detail and index:
                self.out.blank()
            acknowledged = approved and not group.blocked and warning["severity"] == "REVIEW_REQUIRED"
            self.out.warning(warning["severity"], warning["explanation"], indent=indent,
                             resolution=warning["resolution"] if detail or acknowledged else "",
                             approved=acknowledged, acknowledged_only=acknowledged_only)
            if include_paths or acknowledged:
                paths = {self.by_reference[ref].path for ref in warning["units"] if ref in self.by_reference}
                for path in sorted(paths - seen_paths):
                    self.out.text(ui.filename(path), prefix=indent + "  ", role="file")
                seen_paths.update(paths)

    def group_heading(self, group, *, approved=False, acknowledged=False, blocked=False, decision=None):
        status = ("skipped" if decision == "skipped" else "blocked" if group.blocked or blocked or decision == "index"
                  else "approved" if approved and decision != "unselected"
                  else "review" if group.review and not acknowledged else "")
        self.out.group_heading(self.numbers[group.id], group.message.splitlines()[0],
                               width=self.number_width, status=status)

    def selection_status(self, group, decision, explicit):
        indent = " " * (self.number_width + 1)
        self.out.selection_badge(skipped=decision == "skipped", approved=explicit and not group.blocked
                                 and decision not in ("index", "unselected"), indent=indent)
        if decision in ("dependency", "index", "limit"):
            self.out.text(f"Deferred: {STATUS[decision]}.", prefix=indent, role="dependency")
        elif decision == "unselected":
            self.out.text("Not selected", prefix=indent, role="file")
        if group.id in self.local_ids:
            self.out.text("Local only · Withheld from AI", prefix=indent, role="file")

    def plan(self, decisions, *, verbose=False, compact=True, approved=(), explicit=None):
        explicit = approved if explicit is None else explicit
        out = self.out
        out.heading("Proposed commit plan", blank=True)
        out.text(ui.count_label(len(self.groups), "logical change group"))
        for index, group in enumerate(self.groups):
            out.group_gap(index)
            status = decisions.get(group.id)
            self.group_heading(group, approved=group.id in explicit, acknowledged=group.id in approved, decision=status)
            indent = " " * (self.number_width + 1)
            self.file_list(group, compact=compact and not verbose, indent=indent)
            self.selection_status(group, status, group.id in explicit)
            if group.depends_on or group.warnings:
                out.blank()
            self.dependencies(group, indent=indent)
            self.group_warnings(group, indent=indent, detail=verbose, approved=group.id in approved,
                                acknowledged_only=group.id not in explicit)
        self.summary(decisions, approved, explicit=explicit)

    def summary(self, decisions, approved=(), *, warning_review=False, explicit=None):
        out = self.out
        counts = Counter(decisions.values())
        out.screen_summary = " · ".join(
            f"{count} {label}" for count, label in (
                (counts["eligible"], "eligible"),
                (counts["review"], "requires review" if counts["review"] == 1 else "require review"),
                (counts["blocked"] + counts["index"], "blocked"),
            ) if count or label == "eligible"
        )
        reviewable = [group for group in self.groups if group.review and not group.blocked
                      and decisions.get(group.id) != "index"]
        accepted = sum(group.id in approved for group in reviewable)
        outstanding = len(reviewable) - accepted
        if warning_review:
            approved_groups = sum(group.id in (approved if explicit is None else explicit) for group in reviewable)
            acknowledgment = f"{accepted - approved_groups} acknowledged · " if accepted > approved_groups else ""
            review = (f"{approved_groups} approved · {acknowledgment}{outstanding} "
                      f"{'requires' if outstanding == 1 else 'require'} review")
            out.blank()
            out.text(review, prefix="Group review: ")
        out.heading("Plan summary", blank=True)
        out.blank()
        metrics = [("Eligible commits", counts["eligible"])]
        if not warning_review:
            metrics.append(("Requires review", counts["review"]))
            confirmed = sum(decisions.get(key) not in ("skipped", "unselected", "index", "blocked")
                            for key in (approved if explicit is None else explicit))
            if confirmed:
                metrics.append(("Approved groups", confirmed))
        metrics.append(("Blocked", counts["blocked"] + counts["index"]))
        for label, size in (("Awaiting prerequisites", counts["dependency"]),
                            ("Beyond commit limit", counts["limit"]),
                            ("Skipped groups", counts["skipped"]), ("Not selected", counts["unselected"]),
                            ("Excluded paths", len(self.excluded)), ("Withheld paths", len(self.withheld)),
                            ("Ungrouped paths", len(self.ungrouped))):
            if size:
                metrics.append((label, size))
        out.metrics(metrics)
        advisory = any(w["severity"] == "ADVISORY" for group in self.groups for w in group.warnings)
        needs_review = outstanding if warning_review else counts["review"]
        if advisory or needs_review:
            out.blank()
        if advisory:
            out.text("Advisories do not prevent execution.")
        if needs_review:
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
            out.text("These paths were kept out of AI analysis. Paths added locally are labeled in the plan. "
                     "Use --allow-sensitive only if you intend to authorize transmission.")
        for paths, label in ((self.excluded, "Excluded paths"), (self.ungrouped, "Ungrouped paths")):
            if paths:
                out.heading(label, blank=True)
                for path in sorted(paths):
                    out.text(ui.filename(path), prefix="  ", role="file")

    def warning_groups(self, decisions, approved=(), *, explicit=None):
        explicit = approved if explicit is None else explicit
        for index, group in enumerate(group for group in self.groups if group.warnings):
            self.out.group_gap(index)
            self.detail(group, warnings_only=True, approved=group.id in approved,
                        explicit=group.id in explicit, decision=decisions.get(group.id))

    def detail(self, group, *, warnings_only=False, approved=False, explicit=None, decision=None):
        out = self.out
        explicit = approved if explicit is None else explicit
        self.group_heading(group, approved=explicit, acknowledged=approved, decision=decision)
        indent = " " * (self.number_width + 1)
        self.selection_status(group, decision, explicit)
        if not warnings_only:
            out.blank()
            out.text("Files", prefix=indent, role="heading")
            out.blank()
            self.file_list(group, indent=indent)
            if group.depends_on:
                out.blank()
                out.text("Dependencies", prefix=indent, role="heading")
                out.blank()
                self.dependencies(group, indent=indent, detail=True)
        if group.warnings:
            out.blank()
            if not warnings_only:
                out.text("Warnings", prefix=indent, role="heading")
                out.blank()
            self.group_warnings(group, indent=indent, detail=True, show_single_path=warnings_only, approved=approved,
                                acknowledged_only=not explicit)
            if group.review:
                out.blank()
                out.text("Approval applies to this group only. It does not authorize sending sensitive content.",
                         prefix=indent, role="file")

    def diff(self, group):
        units = [self.units[key] for key in group.units]
        proposed = ui.selected_diff(staging.selected_patch(units), [unit for unit in units if unit.kind == "new"])
        if group.includes_staged and self.snapshot.staged:
            return "Currently staged changes\n\n" + decode(self.snapshot.staged) + (
                "\nProposed additions to the index\n\n" + proposed if proposed else "")
        return proposed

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


def main_menu(view, eligible, *, save=False, local=False, publish=None):
    actions = []
    if eligible:
        actions.append(("A", f"Execute eligible commits ({eligible})"))
    actions.extend((("I", "Approve commits individually"), ("S", "Select and reorder groups")))
    if any(group.warnings for group in view.groups) or view.warnings:
        actions.append(("W", "Review warnings"))
    actions.extend((("D", "Inspect diff"), ("E", "Edit commit message"),
                    ("R", "Reanalyze changes"), ("Q", "Cancel")))
    if local:
        actions.insert(-1, ("H", "Review withheld paths"))
    if publish is not None:
        actions.insert(-1, ("P", "Disable publication" if publish else "Enable publication"))
    if save:
        actions.insert(-1, ("V", "Save and exit"))
    view.out.actions(actions)
    view.out.text("Enter a group number to inspect it.")
    view.out.blank()


class Review:
    """Keep decisions independent of the stack of rendered views."""

    def __init__(self, repo, groups, view, maximum, screens, verbose, *, saved=None, save=None, on_execute=None,
                 local=False, publish=None):
        self.repo, self.groups, self.view = repo, groups, view
        self.screens, self.maximum, self.verbose = screens, maximum, verbose
        self.stack = [("plan", None)]
        self.selected, self.skipped, self.approved, self.explicit = (
            saved if saved is not None else (groups, set(), set(), set()))
        self.selected = list(self.selected)
        self.save = save
        self.on_execute = on_execute
        self.local, self.publish = local, publish
        self.notice = ""

    def ask(self, render, label, default="b"):
        def draw(out):
            previous, self.view.out = self.view.out, out
            try:
                render()
                if self.notice:
                    out.text(self.notice)
                    out.blank()
            finally:
                self.view.out = previous

        screen, target = self.stack[-1]
        key = screen, getattr(target, "id", target if isinstance(target, str) else None), label
        answer = self.screens.ask(draw, label, default, key=key).lower().split()
        self.notice = ""
        return answer

    def decisions(self):
        return batch.plan_decisions(self.groups, self.selected, self.approved, bool(self.view.snapshot.staged),
                                    self.maximum, self.skipped)

    def order(self, numbers):
        picked = indices(numbers, len(self.groups))
        if not picked:
            self.notice = "Enter distinct group numbers in execution order."
            return False
        reordered = [self.groups[index] for index in picked]
        prior = set()
        for group in reordered:
            if set(group.depends_on) - prior or (group.includes_staged and prior):
                self.notice = "Select prerequisites first. Put the group with existing staged changes first."
                return False
            prior.add(group.id)
        previously_selected = {group.id for group in self.selected}
        self.skipped.difference_update(group.id for group in reordered if group.id not in previously_selected)
        self.selected = reordered
        return True

    def render_order(self):
        out = self.view.out
        out.heading("Selected execution order", blank=True)
        self.render_group_choices(self.selected)

    def render_group_choices(self, groups):
        decisions = self.decisions()
        for index, group in enumerate(groups):
            self.view.out.group_gap(index)
            decision = decisions[group.id]
            self.view.group_heading(group, approved=group.id in self.explicit,
                                    acknowledged=group.id in self.approved, decision=decision)
            self.view.selection_status(group, decision, group.id in self.explicit)

    def plan(self):
        decisions = self.decisions()
        eligible = sum(status == "eligible" for status in decisions.values())

        def render():
            self.view.plan(decisions, approved=self.approved, explicit=self.explicit, verbose=self.verbose)
            if self.selected != self.groups:
                self.render_order()
            if self.view.local_ids:
                self.view.out.control_text("Local-only plan: Push and Save and exit are unavailable for this run.")
            main_menu(self.view, eligible, save=self.save is not None and not self.view.local_ids,
                      local=self.local and bool(self.view.remaining_withheld()),
                      publish=self.publish if not self.view.local_ids or self.publish else None)

        answer = self.ask(render, "Selection [Q]: ", "q")
        action, *numbers = answer or ["q"]
        if action in ("q", "r") and not numbers:
            return action, set()
        if action == "v" and self.view.local_ids and not numbers:
            self.notice = "Save and exit is unavailable after a withheld path is added locally."
            return None
        if action == "v" and self.save is not None and not self.view.local_ids and not numbers:
            try:
                with self.screens.suspended():
                    self.save(self.selected, self.skipped, self.approved, self.explicit)
                return "saved", set()
            except SmartError as exc:
                self.notice = str(exc)
                return None
        if action == "a" and eligible and not numbers:
            if self.on_execute is not None:
                self.on_execute(self.selected, self.skipped, self.approved, self.explicit, self.publish)
            return [group for group in self.selected if group.id not in self.skipped], self.approved
        if action == "p" and self.publish is not None and not numbers:
            if self.view.local_ids and not self.publish:
                self.notice = "Publication is unavailable after a withheld path is added locally."
                return None
            self.publish = not self.publish
            self.notice = ("Publication enabled for this run. You will review outgoing commits before pushing."
                           if self.publish else "Publication disabled for this run.")
            return None
        if action == "h" and self.local and self.view.remaining_withheld() and not numbers:
            self.stack.append(("withheld", None))
            return None
        if action == "i" and not numbers:
            remaining = [group for group in self.selected if not group.blocked]
            if remaining:
                self.stack.append(("individual", iter(remaining)))
                self.next_individual()
            else:
                self.notice = "No selected groups can be reviewed individually."
            return None
        if action == "w" and not numbers and (self.view.warnings or any(g.warnings for g in self.groups)):
            self.stack.append(("warnings", None))
            return None
        if action == "s":
            if numbers:
                self.order(numbers)
            else:
                self.stack.append(("order", None))
            return None
        if action in ("d", "e"):
            if not numbers:
                self.stack.append(("pick", action))
            else:
                self.inspect_selection(action, numbers)
            return None
        picked = indices([action], len(self.groups)) if not numbers else None
        if picked is not None:
            self.stack.append(("group", self.groups[picked[0]]))
        else:
            self.notice = "Invalid selection. Choose an action or enter a displayed group number."
        return None

    def next_individual(self):
        iterator = self.stack[-1][1]
        group = next(iterator, None)
        if group is None:
            self.stack.pop()
        else:
            self.stack.append(("individual-group", group))

    def edit(self, group):
        try:
            group.message = commit.validate_message(ui.edit(self.repo, group.message, screens=self.screens))
            self.notice = "Commit message updated."
        except SmartError as exc:
            self.notice = str(exc)

    def diff(self, group):
        ui.review_diff(self.screens, self.repo, self.view.diff(group),
                       f"Complete diff for group [{self.view.numbers[group.id]}]",
                       local_only=group.id in self.view.local_ids)

    def withheld(self):
        paths = self.view.remaining_withheld()

        def render():
            self.view.out.heading("Review withheld paths")
            for number, path in enumerate(paths, 1):
                self.view.out.text(ui.filename(path), prefix=f"  [{number}] ")
            self.view.out.actions((("B", "Return to plan"),))

        answer = self.ask(render, "Path number [B]: ")
        if answer in (["b"], ["q"]):
            self.stack.pop()
            return
        picked = indices(answer, len(paths))
        if picked is None or len(picked) != 1:
            self.notice = "Choose one displayed path or return to the plan."
            return
        path = paths[picked[0]]
        units = [unit for unit in self.view.snapshot.units if unit.path == path]
        diff = ui.selected_diff(staging.selected_patch(units), [unit for unit in units if unit.kind == "new"])
        ui.review_diff(self.screens, self.repo, diff, "Local diff · " + ui.filename(path), local_only=True)

        def confirm():
            self.view.out.heading("Add withheld path to local plan")
            self.view.out.text(ui.filename(path))
            self.view.out.text("Commits from this plan will stay local. Push and Save and exit will be unavailable.")
            self.view.out.text("Committing can retain credentials in Git history.")

        if self.ask(confirm, "Add this path for a local commit? [y/N]: ", "n") == ["y"]:
            group = self.view.add_local_group(path)
            self.selected = [*self.selected, group]
            self.explicit.add(group.id)
            self.stack.pop()

    def inspect_selection(self, action, numbers):
        picked = indices(numbers, len(self.groups))
        if picked is None:
            self.notice = "Enter a displayed group number."
            return
        for index in picked:
            group = self.groups[index]
            (self.diff if action == "d" else self.edit)(group)

    def choose(self, kind, action):
        def render():
            if kind == "order":
                self.view.out.heading("Select and reorder groups")
                self.render_order()
                omitted = [group for group in self.groups if group not in self.selected]
                if omitted:
                    self.view.out.heading("Other groups", blank=True)
                    self.render_group_choices(omitted)
                return
            self.view.out.heading("Inspect diff" if action == "d" else "Edit commit message")
            self.render_group_choices(self.groups)

        label = ("Group numbers in execution order [B to return]: " if kind == "order"
                 else "Group number [B to return]: ")
        answer = self.ask(render, label)
        if answer in (["b"], ["q"]):
            self.stack.pop()
        elif kind == "order":
            if self.order(answer):
                self.stack.pop()
        elif indices(answer, len(self.groups)) is None:
            self.notice = "Enter a displayed group number."
        else:
            self.stack.pop()
            self.inspect_selection(action, answer)

    def warnings(self):
        def render():
            self.view.out.heading("Warning review")
            decisions = self.decisions()
            self.view.summary(decisions, self.approved, warning_review=True, explicit=self.explicit)
            self.view.warning_groups(decisions, self.approved, explicit=self.explicit)

        answer = self.ask(render, "Group number to review, or Enter to return: ")
        if answer in (["b"], ["q"]):
            self.stack.pop()
            return
        picked = indices(answer, len(self.groups))
        if picked is not None and len(picked) == 1 and self.groups[picked[0]].warnings:
            self.stack.append(("group-warnings", self.groups[picked[0]]))
        else:
            self.notice = "Enter a displayed group number with warnings."

    def group(self, kind, group):
        if kind == "hunks":
            def render():
                self.view.hunks(group)
                self.view.out.actions((("B", "Return to group details"),))
            if self.ask(render, "Selection [B]: ") in (["b"], ["q"]):
                self.stack.pop()
            else:
                self.notice = "Choose B to return to the group."
            return

        individual = kind == "individual-group"
        back = {"warnings": "warning review", "group": "group details", "individual-group": "group details"}.get(self.stack[-2][0], "plan")
        decision = self.decisions()[group.id]
        can_approve = not group.blocked and decision not in ("index", "skipped", "unselected")
        can_acknowledge = (kind == "group-warnings" and can_approve and group.review
                           and group.id not in self.approved)
        actions = [("D", "View complete diff"), ("F", "View file and hunk details")]
        if group.warnings and kind != "group-warnings":
            actions.append(("W", "Review warnings"))
        actions.append(("E", "Edit commit message"))
        if individual and can_approve:
            actions.append(("Y", "Approve group"))
        elif can_approve and group.id not in self.explicit:
            actions.append(("A", "Approve this group for execution"))
        if can_acknowledge:
            actions.append(("K", "Acknowledge warnings only"))
        if group.id in self.skipped:
            actions.append(("U", "Restore group"))
        if group.id not in self.skipped or individual:
            actions.append(("S", "Keep skipped and continue" if group.id in self.skipped else "Skip group"))
        actions.append(("B", f"Return to {back}"))

        def render():
            self.view.detail(group, warnings_only=kind == "group-warnings", approved=group.id in self.approved,
                             explicit=group.id in self.explicit, decision=decision)
            self.view.out.actions(actions)

        answer = self.ask(render, "Selection [S]: " if individual else "Selection [B]: ",
                          "s" if individual else "b")
        action = answer[0] if len(answer) == 1 else ""
        if action in ("b", "q"):
            self.stack.pop()
            if individual:
                self.stack.pop()
        elif action == "d":
            self.diff(group)
        elif action == "f":
            self.stack.append(("hunks", group))
        elif action == "w" and group.warnings and kind != "group-warnings":
            self.stack.append(("group-warnings", group))
        elif action == "e":
            self.edit(group)
        elif action == "a" and can_approve and not individual:
            if not group.review or group.id in self.approved or self.ask(
                    lambda: self.view.detail(group, warnings_only=True, decision=decision),
                        "Approve this review-required group? [y/N]: ", "n") == ["y"]:
                if group.review:
                    self.approved.add(group.id)
                self.explicit.add(group.id)
        elif action == "k" and can_acknowledge:
            def confirm_warning():
                self.view.detail(group, warnings_only=True, decision=decision)
                self.view.out.text("Acknowledgment can make an already selected group eligible.")
            if self.ask(confirm_warning, "Acknowledge these warnings? [y/N]: ", "n") == ["y"]:
                self.approved.add(group.id)
        elif action == "u" and group.id in self.skipped:
            self.skipped.remove(group.id)
        elif action == "s" or (action == "y" and individual and can_approve):
            if action == "s":
                self.skipped.add(group.id)
                self.approved.discard(group.id)
                self.explicit.discard(group.id)
            else:
                if group.review:
                    self.approved.add(group.id)
                self.explicit.add(group.id)
            if individual:
                self.stack.pop()
                self.next_individual()
        else:
            self.notice = "Choose one of the available actions."

    def run(self):
        while self.stack:
            kind, payload = self.stack[-1]
            if kind == "plan":
                result = self.plan()
                if result is not None:
                    return result
            elif kind in ("order", "pick"):
                self.choose(kind, payload)
            elif kind == "warnings":
                self.warnings()
            elif kind == "withheld":
                self.withheld()
            else:
                self.group(kind, payload)


def approve(repo, groups, view, maximum, *, style="screen", verbose=False, diff=None, saved=None, save=None,
            on_execute=None, local=False, publish=None):
    with Screens(style, diff=diff) as screens:
        return Review(repo, groups, view, maximum, screens, verbose, saved=saved, save=save, on_execute=on_execute,
                      local=local, publish=publish).run()
