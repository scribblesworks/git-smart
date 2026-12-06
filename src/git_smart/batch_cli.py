"""Batch planning, approval, execution and publication workflows."""

import argparse
import json
import sys
from collections import Counter

from . import batch, commit, planning, publication, staging, ui
from .git import SmartError, decode
from .safety import safe_path


def add_options(options):
    execution = options.add_mutually_exclusive_group()
    execution.add_argument("--auto", action="store_true", help="commit eligible groups without prompting")
    execution.add_argument("--interactive", action="store_true", help="override the configured automatic mode")
    options.add_argument("--repair-attempts", type=int, metavar="N",
                         help="targeted repair attempts for a rejected plan (0 to 5)")
    options.add_argument("--diagnostics", action="store_true",
                         help="emit sanitized validation trace records to stderr")
    options.add_argument("--max-commits", type=int, metavar="N", help="limit commits in this execution")
    options.add_argument("--push", action=argparse.BooleanOptionalAction, default=None,
                         help="enable or disable publication after the batch")
    options.add_argument("--remote", help="publication remote (default origin)")
    options.add_argument("--include-existing-commits", action="store_true",
                         help="authorize publishing commits that already exist")
    options.add_argument("--set-upstream", action="store_true",
                         help="authorize remote branch creation and configure tracking")


def show_plan(groups, snapshot, visible, withheld, verbose):
    print(f"\nFound {len(groups)} logical change group(s).")
    totals = Counter(unit.path for unit in visible)
    for number, group in enumerate(groups, 1):
        print(f"[{number}] {ui.clean(group.message.splitlines()[0])}")
        counts = Counter(unit.path for unit in visible if unit.id in group.units)
        for path, count in counts.items():
            partial = f" ({count} of {totals[path]} hunks)" if count < totals[path] else ""
            print(f"    {path!r}{partial}")
        if group.includes_staged:
            print("    Includes existing staged changes")
        if group.depends_on:
            print("    Depends on " + ", ".join(group.depends_on))
        for severity, category in dict.fromkeys((w["severity"], w["category"]) for w in group.warnings):
            print(ui.color(f"    {severity}: {category.replace('_', ' ')}", 33))
        if verbose:
            show_warnings(group)
    if snapshot.excluded:
        print("Excluded: " + ", ".join(repr(path) for path in snapshot.excluded))
    if withheld:
        print(ui.color("Sensitive changes withheld: " + ", ".join(repr(path) for path in withheld), 33))
    print(f"{sum(not group.review for group in groups)} group(s) without review-required warnings.")


def show_warnings(group):
    for entry in group.warnings:
        print(ui.clean(f"    {entry['code']}: {entry['explanation']}"))
        if entry["resolution"]:
            print("    " + ui.clean(entry["resolution"]))


def inspect(repo, group, snapshot):
    print("\n" + ui.clean(group.description) + "\n" + ui.clean(group.message))
    show_warnings(group)
    diff = snapshot.staged if group.includes_staged else b""
    diff += staging.selected_patch(unit for unit in snapshot.units if unit.id in group.units)
    additions = [f"{unit.path!r}\n{decode(unit.preview)}" for unit in snapshot.units
                 if unit.id in group.units and unit.kind == "new"]
    ui.pager(repo, "\n".join([decode(diff), *additions]))


def approve(repo, groups, snapshot):
    approved_reviews = set()
    while True:
        answer = ui.ask(
            "[A] Execute eligible  [I] Approve individually  [S numbers] Select/order\n"
            "[D number] Diff  [E number] Edit  [R] Reanalyze  [Q] Cancel: ", "q"
        ).lower().split()
        if not answer or answer[0] in ("q", "r"):
            return answer[0] if answer else "q", set()
        action, *numbers = answer
        if action == "a":
            return groups, approved_reviews
        if action == "i":
            for group in groups:
                inspect(repo, group, snapshot)
                while True:
                    choice = ui.ask("[Y] Approve  [E] Edit  [S] Skip  [Q] Cancel [S]: ", "s").lower()
                    if choice == "e":
                        group.message = commit.validate_message(ui.edit(repo, group.message))
                        continue
                    break
                if choice == "q":
                    return "q", set()
                if choice == "y":
                    approved_reviews.add(group.id)
            return [group for group in groups if group.id in approved_reviews], approved_reviews
        if not numbers or any(not number.isascii() or not number.isdecimal() or len(number) > 5
                              for number in numbers):
            continue
        indices = [int(number) - 1 for number in numbers]
        if len(set(indices)) != len(indices) or any(not 0 <= index < len(groups) for index in indices):
            continue
        selected = [groups[index] for index in indices]
        if action in ("d", "e"):
            for group in selected:
                inspect(repo, group, snapshot)
                if action == "e":
                    group.message = commit.validate_message(ui.edit(repo, group.message))
            continue
        if action == "s":
            prior = set()
            for group in selected:
                if set(group.depends_on) - prior or (group.includes_staged and prior):
                    print("Select prerequisites first and put the existing index first.")
                    break
                prior.add(group.id)
            else:
                for group in selected:
                    if group.review:
                        inspect(repo, group, snapshot)
                        if ui.ask("Approve this flagged group? [y/N]: ", "n").lower() == "y":
                            approved_reviews.add(group.id)
                return selected, approved_reviews


def publication_preview(repo, args, remote, initial, preview):
    result = {"status": "preview" if preview else "ready", "remote": remote}
    try:
        target = publication.destination(repo, remote, args.set_upstream)
        result.update(branch=target.ref.removeprefix("refs/heads/"),
                      upstream_setup=not target.upstream)
        base = repo.revision("@{upstream}") if preview and target.upstream else b""
        if not preview:
            base = publication.advertised(repo, target)
        result["existing_commits"] = publication.outgoing(repo, base, initial)
        if preview:
            result["basis"] = "local tracking ref" if base else "no local tracking ref"
        if not base and not preview and not args.set_upstream:
            raise SmartError("Remote branch is missing. Use --set-upstream to authorize creation.")
        return result, target, base
    except SmartError as exc:
        result.update(status="blocked", reason=str(exc))
        return result, None, b""


def show_publication(info):
    label = ui.clean(info.get("remote", "") + "/" + info.get("branch", ""))
    print(f"Publication {info['status']}: {label}")
    if info.get("basis"):
        print("  Preview basis: " + info["basis"])
    if info.get("upstream_setup"):
        print("  Upstream setup requested.")
    if info.get("reason"):
        print("  " + ui.clean(info["reason"]))
    for blocker in info.get("potential_blockers", []):
        print("  " + ui.clean(blocker))
    for item in info.get("outgoing", info.get("existing_commits", [])):
        print("  " + ui.clean(item))


def finish_publication(repo, args, info, target, base, head, completed, auto, include, execute):
    if not execute or target is None:
        return 3 if info["status"] == "blocked" else 0
    try:
        with args.activity.run("Validating remote", phase="remote"):
            if publication.advertised(repo, target) != base:
                raise SmartError("Remote changed during batch execution. Review the outgoing commits again.")
            outgoing = publication.outgoing(repo, base, head)
        info["outgoing"] = outgoing
        if not outgoing:
            info.update(status="up_to_date")
            return 0
        existing = [line for line in outgoing if line.split(" ", 1)[0] not in completed]
        info["existing_commits"] = existing
        if auto and existing and not include:
            raise SmartError("Pre-existing commits would be published. Use --include-existing-commits to authorize them.")
        if not auto:
            show_publication(info)
            while True:
                answer = ui.ask("[P] Push  [D] Review outgoing commits  [L] Leave local [L]: ", "l").lower()
                if answer == "d":
                    ui.pager(repo, "\n".join(outgoing))
                elif answer == "p":
                    break
                elif answer in ("l", "q"):
                    info.update(status="left_local")
                    return 0
        publication.publish(
            repo, target, base, head, args.set_upstream,
            validation_context=lambda: args.activity.run("Validating remote", phase="remote"),
            push_context=lambda: args.activity.run(f"Pushing to {target.remote}", phase="push"),
        )
        info.update(status="pushed")
        return 0
    except SmartError as exc:
        info.update(status="blocked", reason=str(exc))
        return 3


def execute_groups(repo, args, snapshot, groups, selected, approvals, maximum, limit, branch, data, show_commit_output, regenerate):
    remaining = {unit.id: unit for unit in snapshot.units}
    pending = {group.id: {"id": group.id, "status": "pending"} for group in groups}
    data["results"] = list(pending.values())
    done = set()
    head = snapshot.head
    has_staged = bool(snapshot.staged)
    selected_ids = {group.id for group in selected}
    for group in groups:
        if group.id not in selected_ids:
            pending[group.id].update(status="skipped", reason="not selected")
    for number, group in enumerate(selected, 1):
        item = pending[group.id]
        reasons = []
        if group.review and group.id not in approvals:
            reasons.append("review required")
        if set(group.depends_on) - done:
            reasons.append("prerequisite skipped")
        if has_staged and not group.includes_staged:
            reasons.append("existing staged changes need review")
        if maximum is not None and len(done) >= maximum:
            reasons.append("commit limit reached")
        if reasons:
            item.update(status="skipped", reason="; ".join(reasons))
            continue
        try:
            if not args.json and not args.presentation.silent:
                print(f"[{number}/{len(selected)}] {ui.clean(group.message.splitlines()[0])}", flush=True)
            phase = "repository_state"
            with args.activity.run(f"Validating patch ({number}/{len(selected)})", phase="stage"):
                current = staging.StagePlan.capture(repo, limit, snapshot.excluded)
                if (current != snapshot or repo.git("symbolic-ref", "-q", "HEAD", check=False) != branch):
                    raise SmartError("Repository changed since the last validated snapshot. Reanalyze.")
                matched = batch.reconcile(remaining, current)
                if not set(group.units) <= matched.keys():
                    raise SmartError("Identical remaining hunks cannot be matched safely. Reanalyze.")
                if group.units:
                    phase = "patch_validation"
                    prepared = staging.stage(repo, current, {matched[key].id for key in group.units},
                                             limit, capture_result=True)
                else:
                    prepared = staging.StageResult(repo.git("ls-files", "--stage", "-z"),
                                                   current.staged, False)
            phase = "repository_state"
            for key in group.units:
                del remaining[key]
            staged = commit.CommitPlan.capture(repo, False)
            if (not staged.diff or staged.head != head or staged.branch != branch
                    or staged.diff != prepared.diff
                    or repo.git("ls-files", "--stage", "-z") != prepared.entries):
                raise SmartError("Actual index differs from the approved staging result. Reanalyze.")
            # Exact match against the index produced by the approved patches
            # binds the provisional message to these actual staged changes.
            batch.reconcile(remaining, staging.StagePlan.capture(repo, limit, snapshot.excluded))
            if not args.json and not args.presentation.silent and group.units:
                print(f"  Staged {len(group.units)} unit(s).")
            proposed = regenerate(staged) if prepared.transformed else group.message
            new_head, message = ui.active_commit(
                args.activity, f"Committing ({number}/{len(selected)})", repo, staged, proposed,
                output=None if args.json else show_commit_output,
            )
            item.update(commit=new_head, message=message)
            batch.verify_commit(repo, head, new_head, branch, prepared.entries)
            head = new_head.encode()
            item.update(status="committed")
            done.add(group.id)
            has_staged = False
            if not args.json:
                print(ui.color(f"  Committed: {new_head}", 32))
            commit.validate_message(message)
            snapshot = staging.StagePlan.capture(repo, limit, snapshot.excluded)
            if (snapshot.head != head or snapshot.staged
                    or repo.git("ls-files", "--stage", "-z") != prepared.entries):
                raise SmartError("HEAD or the index changed after the commit. Reanalyze.")
            batch.reconcile(remaining, snapshot)
        except KeyboardInterrupt:
            if item["status"] != "committed":
                item.update(status="pending", reason="interrupted")
            data.update(status="interrupted", error="Batch interrupted. Review the current Git state.")
            return 130, repo.revision("HEAD"), done
        except (SmartError, OSError) as exc:
            error = str(exc) if isinstance(exc, SmartError) else "A required Git file or executable could not be accessed."
            if item["status"] != "committed":
                item.update(status="failed", reason=error)
            data["warnings"].append(batch.warning(
                getattr(exc, "code", "batch-execution"), "BLOCKING",
                phase if phase == "patch_validation" else getattr(exc, "category", phase),
                error, group=group.id,
                units=next(item["units"] for item in data["groups"] if item["id"] == group.id),
            ))
            data.update(status="failed", error=error)
            return 2, head, done
    return 0, head, done


def excluded_changes(repo, snapshot):
    if not snapshot.excluded:
        return [], []
    full_scope, full_options = staging.scope_options(())
    scope, options = staging.scope_options(snapshot.excluded)
    staged = set(staging.staged_paths(repo, full_scope, full_options)) - set(snapshot.staged_paths)
    tracked = set(staging.tracked_paths(repo, full_scope, full_options)) - set(
        staging.tracked_paths(repo, scope, options)
    )
    untracked = set(staging.untracked_paths(repo, full_scope, full_options)) - set(
        staging.untracked_paths(repo, scope, options)
    )
    return sorted(staged | tracked | untracked), sorted(staged)


def run(repo, args, config, interactive, *, analyze, local_paths, show_commit_output, defaults, fallback):
    mode, limit_commits, push_config, include_config, remote_config, repairs = defaults
    if args.repair_attempts is not None:
        repairs = args.repair_attempts
    auto = args.auto or (not args.interactive and mode == "auto")
    interactive = interactive and not auto
    execute = not args.dry_run and (auto or interactive)
    push = push_config if args.push is None else args.push
    remote = args.remote or remote_config
    include = args.include_existing_commits or include_config
    maximum = args.max_commits if args.max_commits is not None else limit_commits
    excluded = tuple(dict.fromkeys(local_paths(repo, args.exclude)))
    context_limit = config[2]
    if auto and execute:
        args.presentation.remark("automatic_start")
    while True:
        branch = repo.git("symbolic-ref", "-q", "HEAD", check=False)
        with args.activity.run("Inspecting working tree", phase="repository"):
            snapshot = staging.StagePlan.capture(repo, context_limit, excluded)
            excluded_paths, staged_exclusions = excluded_changes(repo, snapshot)
        warnings = []
        if staged_exclusions:
            warnings.append(batch.warning(
                "excluded-index", "BLOCKING", "repository_state",
                "Excluded paths are already staged. Review the index before running the batch.",
                units=[safe_path(path) for path in staged_exclusions],
            ))
        visible, withheld = ((snapshot.units, set()) if args.allow_sensitive
                             else batch.filter_units(snapshot.units, config[3]))
        withheld = sorted(safe_path(path) for path in withheld)
        if withheld:
            warnings.append(batch.warning(
                "withheld-content", "BLOCKING", "sensitive_content",
                "Sensitive paths were omitted before transmission.",
                units=withheld, resolution="Review the paths locally or exclude them explicitly.",
            ))
        groups, ungrouped = [], set()
        repaired = 0
        catalog = batch.UnitCatalog(snapshot.units, visible, excluded)
        if not staged_exclusions and (visible or snapshot.staged):
            context = snapshot.context([])
            context["units"] = [
                {**unit, "id": catalog.ids[unit["id"]]} for unit in context["units"]
                if catalog.ids[unit["id"]] in catalog.visible
            ]
            context["valid_units"] = [unit for unit in catalog.visible if unit not in catalog.conflicts]
            context["unassignable_units"] = sorted(catalog.conflicts)
            context["recent_subjects"] = decode(repo.git("log", "-12", "--format=%s", check=False)) if snapshot.head else ""
            paths = [*snapshot.staged_paths, *(unit.path for unit in visible)]
            try:
                validation, repaired = planning.requested_plan(
                    args, config, context, paths, snapshot.staged_paths, analyze, catalog, repairs
                )
            except planning.PlanFailure as exc:
                if not interactive:
                    raise
                print(f"Error: {exc}", file=sys.stderr, flush=True)
                args.presentation.remark("backend_failure")
                answer = ui.ask("[R] Reanalyze  [S] Single-group smart add  [Q] Cancel [Q]: ", "q").lower()
                if answer == "r":
                    continue
                if answer == "s":
                    add_args = argparse.Namespace(**vars(args))
                    add_args.yes = add_args.all = add_args.interactive = False
                    add_args.paths = []
                    return fallback(repo, add_args)
                return 130
            groups, ungrouped = validation.groups, validation.ungrouped
        if snapshot.staged and not staged_exclusions and not any(g.includes_staged for g in groups):
            warnings.append(batch.warning(
                "unassigned-index", "REVIEW_REQUIRED", "repository_state",
                "The plan did not assign the existing index to a first commit.",
                resolution="Review or commit the existing index separately and reanalyze.",
            ))
        grouped_units = {unit.id: unit for unit in visible}
        data = {
            "status": "analysis", "backend": config[0],
            "repair_attempts": repaired,
            "groups": [{**vars(group), "units": [catalog.ids[key] for key in group.units], "changes": [
                {"unit": catalog.ids[key], "path": grouped_units[key].path, "kind": grouped_units[key].kind}
                for key in group.units
            ]} for group in groups],
            "staged_paths": list(snapshot.staged_paths),
            "exclusions": [safe_path(path) for path in excluded],
            "excluded_changes": [safe_path(path) for path in excluded_paths],
            "ungrouped": [{"unit": catalog.ids[key], "path": grouped_units[key].path}
                          for key in sorted(ungrouped)],
            "withheld": withheld, "warnings": warnings,
        }
        if not args.json:
            if not (args.presentation.silent and execute and not interactive) or args.verbose or args.debug:
                show_plan(groups, snapshot, visible, withheld, args.verbose or args.debug)
            else:
                for group in groups:
                    if group.warnings:
                        print(f"Group {group.id}")
                        show_warnings(group)
            for item in warnings:
                print(ui.color(item["explanation"], 33))
                if item["code"] == "excluded-index":
                    for path in item["units"]:
                        print(f"  {path!r}")
        if groups:
            args.presentation.remark("analysis_complete")
        if withheld and not staged_exclusions:
            args.presentation.remark("sensitive")
        elif not staged_exclusions and any(group.review for group in groups):
            args.presentation.remark("warning")
        elif excluded_paths and not staged_exclusions:
            args.presentation.remark("excluded")
        selected, approvals = groups, set()
        if execute and interactive and groups:
            selected, approvals = approve(repo, groups, snapshot)
            if selected == "r":
                continue
            if selected == "q":
                data.update(status="cancelled")
                if args.json:
                    print(json.dumps(data))
                else:
                    print("Batch cancelled.")
                args.presentation.remark("cancelled")
                return 130
        break

    can_execute = execute and not staged_exclusions and (bool(groups) or push)
    target, base = None, b""
    if push:
        with args.activity.run("Validating publication target", phase="remote"):
            info, target, base = publication_preview(repo, args, remote, snapshot.head, not can_execute)
        if info["status"] == "preview":
            blockers = []
            if info["basis"] == "no local tracking ref" and not info["upstream_setup"]:
                blockers.append("Remote branch state could not be determined from local tracking.")
            if auto and not include and info.get("existing_commits"):
                blockers.append("Automatic publication may require --include-existing-commits.")
            if withheld or staged_exclusions:
                blockers.append("Resolve the batch's safety warnings before publication.")
            info["potential_blockers"] = blockers
        data["publication"] = info
    if not can_execute:
        code = 2 if staged_exclusions else 0
        if staged_exclusions or (execute and not groups and (withheld or snapshot.staged)):
            data.update(status="blocked")
            code = 2
        elif not groups and not push:
            code = 2 if withheld else 1
        if args.json:
            print(json.dumps(data))
        elif push:
            show_publication(info)
        elif code == 1:
            print("No eligible changes to stage or commit.")
            args.presentation.remark("nothing")
        return code

    data["status"] = "complete"
    def regenerate(plan):
        response = analyze("commit", args, config, plan.context(repo), plan.paths, interactive)
        if response["warnings"] or response["concerns"]:
            raise SmartError("Regenerated message requires review. Review the staged diff with git sc.")
        return commit.message(response)

    code, head, done = execute_groups(repo, args, snapshot, groups, selected, approvals, maximum,
                                     context_limit, branch, data, show_commit_output, regenerate)
    if not args.json:
        results = Counter(item["status"] for item in data["results"])
        print(f"Commits created: {results['committed']}. Groups skipped: {results['skipped']}. "
              f"Groups failed: {results['failed']}. Groups pending: {results['pending']}.")
        for item in data["results"]:
            if item["status"] != "committed":
                print(ui.clean(f"  {item['id']}: {item['status']} {item.get('reason', '')}"))
                if item.get("commit"):
                    print(f"    Git reported commit {item['commit']}. Review it locally.")
        for key, label in (("excluded_changes", "Excluded changes"), ("ungrouped", "Ungrouped changes")):
            paths = {item["path"] if isinstance(item, dict) else item for item in data[key]}
            if paths:
                print(f"{label}: " + ", ".join(repr(path) for path in sorted(paths)))
        if data.get("error"):
            print("Error: " + data["error"], file=sys.stderr, flush=True)
    if push:
        if code or withheld or (snapshot.staged and not done):
            info.update(status="blocked", reason="Batch safety checks, interrupted work, or unresolved index prevented publication.")
            code = code or 3
        else:
            completed = {item["commit"] for item in data["results"] if item["id"] in done}
            try:
                code = finish_publication(repo, args, info, target, base, head, completed,
                                          auto, include, execute)
            except KeyboardInterrupt:
                info.update(status="interrupted", reason="Check the remote branch for publication status.")
                code = 130
        if not args.json:
            show_publication(info)
    if args.json:
        print(json.dumps(data))
    elif code == 130:
        args.presentation.remark("cancelled")
    elif code == 3:
        args.presentation.remark("push_failure")
    elif code == 2 and any(item["category"] == "patch_validation" for item in warnings):
        args.presentation.remark("patch_failure")
    elif code == 0 and push and info["status"] == "pushed":
        args.presentation.remark("push_success")
    elif code == 0 and done and len(done) == len(groups):
        args.presentation.remark("batch_success")
    return code
