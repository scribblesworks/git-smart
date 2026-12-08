"""Batch planning, approval, execution and publication workflows."""

import argparse
import json
import sys
from collections import Counter
from contextlib import ExitStack
from pathlib import Path

from . import batch, batch_view, commit, planning, publication, recovery, session, staging, ui
from .config import reasoning
from .git import SmartError, decode
from .models import SchemaError, validate
from .safety import check_context, safe_path
from .terminal import external
from .screens import Screens


ROOT = Path(__file__).resolve().parents[2]
STALE_SESSION = "Saved session is stale. Reanalyze with git sm or clear it with git sm session clear."


def add_options(options):
    drafts = options.add_mutually_exclusive_group()
    drafts.add_argument("--resume", action="store_true", help="resume the saved draft for this worktree")
    drafts.add_argument("--replan", action="store_true", help="request a fresh AI plan instead of reusing cached analysis")
    execution = options.add_mutually_exclusive_group()
    execution.add_argument("--auto", action="store_true", help="skip Git Smart approvals (native signing and authentication may still prompt)")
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


def show_publication(info, out=None):
    out = out or ui.Display()
    label = ui.clean(info.get("remote", "") + "/" + info.get("branch", ""))
    out.text(f"Publication {info['status']}: {label}")
    if info.get("basis"):
        out.text("  Preview basis: " + info["basis"])
    if info.get("upstream_setup"):
        out.text("  Upstream setup requested.")
    if info.get("reason"):
        out.text("  " + ui.clean(info["reason"]))
    for blocker in info.get("potential_blockers", []):
        out.text("  " + ui.clean(blocker))
    for item in info.get("outgoing", info.get("existing_commits", [])):
        out.text("  " + ui.clean(item))


def finish_publication(repo, args, info, target, base, head, completed, auto, include, execute):
    if not execute or target is None:
        return 3 if info["status"] == "blocked" else 0
    try:
        with external(activity=args.activity, restore_cursor=not args.json):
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
            with Screens(args.navigation_style, diff=args.diff_preferences) as screens:
                def render(out):
                    show_publication(info, out)
                    out.actions((("P", "Push"), ("D", "Review outgoing commits"), ("L", "Leave local")))
                while True:
                    answer = screens.ask(render, "Selection [L]: ", "l").lower()
                    if answer == "d":
                        ui.review_diff(screens, repo, "\n".join(outgoing), "Outgoing commits", changes=False)
                    elif answer == "p":
                        break
                    elif answer in ("l", "q"):
                        info.update(status="left_local")
                        return 0
        human_output = not args.json and not args.presentation.silent
        if human_output:
            ui.Display().text(f"Pushing to {target.label()}…")
        with external(activity=args.activity, restore_cursor=not args.json):
            publication.publish(repo, target, base, head, args.set_upstream,
                                live_output=human_output and sys.stderr.isatty())
        info.update(status="pushed")
        return 0
    except SmartError as exc:
        info.update(status="blocked", reason=str(exc))
        return 3


def execute_groups(repo, args, snapshot, groups, selected, approvals, maximum, limit, branch, data, show_commit_output, regenerate, *, journal=None, recovered=None, publish_target=None, skipped=(), explicit=(), local_ids=()):
    remaining = {unit.id: unit for unit in snapshot.units}
    pending = {group.id: {"id": group.id, "status": "pending"} for group in groups}
    data["results"] = list(pending.values())
    done = set()
    head = snapshot.head
    has_staged = bool(snapshot.staged)
    selected_ids = {group.id for group in selected}
    for group in groups:
        if group.id not in selected_ids:
            pending[group.id].update(status="skipped", reason="skipped by user" if group.id in skipped else "not selected")
    decisions = batch.schedule(selected, approvals, has_staged, maximum)
    runnable = []
    for group in selected:
        status = decisions[group.id]
        if status == "eligible":
            runnable.append(group)
        else:
            pending[group.id].update(status="skipped", reason=batch_view.STATUS[status])
    if recovered is not None:
        remaining = recovered
        pending = journal.data["results"]
        data["results"] = list(pending.values())
        done = {key for key, item in pending.items() if item["status"] == "committed"}
        by_id = {group.id: group for group in groups}
        runnable = [by_id[key] for key in journal.data["queue"] if key not in done]
    elif journal is not None and (runnable or publish_target is not None):
        journal.begin(repo, branch, snapshot, runnable, pending, publish_target)
    if journal is not None and journal.data is None:
        journal = None
    if runnable and not args.json and not args.presentation.silent:
        ui.Display().heading("Executing " + ui.count_label(len(runnable), "eligible commit"), blank=True)
    for number, group in enumerate(runnable, 1):
        item = pending[group.id]
        try:
            if not args.json and not args.presentation.silent:
                out = ui.Display()
                out.blank()
                out.text(group.message.splitlines()[0], prefix=f"[{number}/{len(runnable)}] ",
                         role="subject", prefix_role="key")
                out.selection_badge(approved=group.id in explicit)
            phase = "repository_state"
            retrying_commit = (journal is not None and journal.data["phase"] == "commit"
                               and journal.data["current"] == group.id)
            if retrying_commit:
                staged = commit.CommitPlan.capture(repo, False)
                entries = repo.git("ls-files", "--stage", "-z")
                if session.checksum(entries) != journal.data["entries"] or staged.head != head or staged.branch != branch:
                    raise SmartError("The staged index differs from the commit checkpoint.")
                if recovery.repository_state(repo, branch, staging.StagePlan.capture(repo, limit, snapshot.excluded)) != journal.data["expected"]:
                    raise SmartError("The repository changed after the interrupted commit was reviewed.")
                prepared = staging.StageResult(entries, staged.diff, False)
                proposed = journal.data["message"]
            else:
                if journal is not None:
                    journal.staging(group)
                with args.activity.run(f"Validating patch ({number}/{len(runnable)})"):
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
                    ui.Display().text("Staged " + ui.count_label(len(group.units), "unit") + ".", prefix="    ")
                if (journal is not None or local_ids) and prepared.transformed:
                    raise SmartError("A Git filter changed the selected content. Review the staged changes and reanalyze.")
                proposed = regenerate(staged) if prepared.transformed else group.message
                if journal is not None:
                    candidate = staging.StagePlan.capture(repo, limit, snapshot.excluded)
                    if (candidate.index != staged.index or candidate.staged != staged.diff
                            or candidate.head != staged.head):
                        raise SmartError("The index changed before the commit checkpoint.")
                    journal.committing(repo, branch, candidate, group, prepared.entries, proposed)
            if not args.json and not args.presentation.silent:
                ui.Display().text("Creating commit…", prefix="    ")
            new_head, message = ui.create_commit(
                args.activity, repo, staged, proposed, output=None if args.json else show_commit_output,
            )
            item.update(commit=new_head, message=message)
            batch.verify_commit(repo, head, new_head, branch, prepared.entries)
            head = new_head.encode()
            item.update(status="committed")
            done.add(group.id)
            if not args.json:
                ui.Display().text(new_head, prefix="    Committed: ", prefix_role="success")
            commit.validate_message(message)
            snapshot = staging.StagePlan.capture(repo, limit, snapshot.excluded)
            if (snapshot.head != head or snapshot.staged
                    or repo.git("ls-files", "--stage", "-z") != prepared.entries):
                raise SmartError("HEAD or the index changed after the commit. Reanalyze.")
            batch.reconcile(remaining, snapshot)
            if journal is not None:
                journal.committed(repo, branch, snapshot, group.id, new_head, message)
        except KeyboardInterrupt:
            if journal is not None:
                journal.failed("Interrupted", repo)
            if item["status"] != "committed":
                item.update(status="pending", reason="interrupted")
            data.update(status="interrupted", error="Batch interrupted. Review the current Git state.")
            return 130, repo.revision("HEAD"), done
        except (SmartError, OSError) as exc:
            if journal is not None:
                journal.failed("Git commit" if journal.data["phase"] == "commit" else "Staging or validation", repo)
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


def run(repo, args, config, interactive, **options):
    with ExitStack() as locks:
        return run_batch(repo, args, config, interactive, locks, **options)


def run_batch(repo, args, config, interactive, locks, *, analyze, local_paths, show_commit_output, defaults, fallback):
    mode, limit_commits, push_config, include_config, remote_config, repairs = defaults
    if args.repair_attempts is not None:
        repairs = args.repair_attempts
    auto = args.auto or (not args.resume and not args.interactive and mode == "auto")
    interactive = interactive and not auto
    execute = not args.dry_run and (auto or interactive)
    push = push_config if args.push is None else args.push
    remote = args.remote or remote_config
    include = args.include_existing_commits or include_config
    maximum = args.max_commits if args.max_commits is not None else limit_commits
    options = {"backend": config[0], "model": config[1].get("model"),
               "effort": reasoning(args.user_config, config[0], "batch", args)[0], "maximum": maximum}
    excluded = tuple(dict.fromkeys(local_paths(repo, args.exclude)))
    context_limit = config[2]
    store = session.Store(repo)
    cache = session.Store(repo, session.CACHE)
    refresh = args.replan
    draft = store.read_checked() if args.resume else None
    previous_draft = draft
    interrupted = None
    if not args.resume:
        try:
            interrupted = store.read_checked()
        except (SmartError, OSError):
            interrupted = None
        if execute and interrupted and interrupted.get("execution") is not None:
            if not interactive:
                raise SmartError("A previous execution needs recovery. Use git sm session status or git sm --resume.")
            draft = previous_draft = interrupted
    if args.resume and draft is None:
        if args.session_status:
            print("No saved session for this worktree.")
            return 0
        raise SmartError("No saved session for this worktree.")
    if draft is not None:
        if args.allow_sensitive:
            raise SmartError("Saved sessions cannot be resumed with --allow-sensitive.")
        if args.exclude and excluded != tuple(draft["excluded"]):
            raise SmartError("Exclusions differ from the saved session. Reanalyze or use its saved exclusions.")
        excluded = tuple(draft["excluded"])
        saved_options = draft["options"]
        if args.max_commits is not None and args.max_commits != saved_options["maximum"]:
            raise SmartError("Explicit maximum conflicts with the saved plan. Omit it or start a new analysis.")
        if any(value is not None and value != saved_options[key] for key, value in (
                ("backend", args.backend), ("model", args.model), ("effort", args.effort))):
            print("Generation overrides apply to new analysis. Continuing with the validated saved plan.", file=sys.stderr)
        maximum = saved_options["maximum"]
    if auto and execute:
        args.presentation.remark("automatic_start")
    schema = (ROOT / "schemas/smart-batch.json").read_bytes()
    prompt = (ROOT / "prompts/smart-batch.md").read_bytes()
    material = session.material(store, config, args.warning_policy, schema.hex(), prompt.hex())
    if draft is not None and draft.get("execution") is not None:
        recovered = resume_execution(repo, args, config, interactive, auto, execute, locks, store, draft,
                                     material, schema, excluded, show_commit_output, maximum, remote, push)
        if recovered is not None:
            return recovered
        draft = None
        refresh = True
        excluded = tuple(dict.fromkeys(local_paths(repo, args.exclude)))
        maximum = options["maximum"]
    while True:
        branch = repo.git("symbolic-ref", "-q", "HEAD", check=False)
        with args.activity.run("Inspecting working tree"):
            snapshot = staging.StagePlan.capture(repo, context_limit, excluded)
            excluded_paths, staged_exclusions = excluded_changes(repo, snapshot)
        warnings = []
        if staged_exclusions:
            warnings.append(batch.warning(
                "excluded-index", "BLOCKING", "repository_state",
                "Excluded paths are already staged. Review the index before running the batch.",
                units=[safe_path(path) for path in staged_exclusions],
            ))
        visible, findings = ((snapshot.units, {}) if args.allow_sensitive
                             else batch.filter_units(snapshot.units, config[3]))
        withheld = sorted(safe_path(path) for path in findings)
        if withheld:
            warnings.append(batch.warning(
                "withheld-content", "BLOCKING", "sensitive_content",
                "Sensitive paths were omitted before transmission.",
                units=withheld, resolution="Review the paths locally or exclude them explicitly.",
            ))
        groups, ungrouped = [], set()
        repaired = 0
        response, saved, state = None, None, None
        if draft is not None and (staged_exclusions or not (visible or snapshot.staged)):
            store.consume(draft)
            raise SmartError("Saved session is stale and was removed. Review staged changes or reanalyze.")
        if (staged_exclusions or not (visible or snapshot.staged)) and not args.allow_sensitive:
            try:
                cache.remove_cache()
                if interrupted and interrupted.get("execution") is None and tuple(interrupted["excluded"]) == excluded:
                    store.consume(interrupted)
            except (SmartError, OSError):
                pass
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
            state = session.fingerprint(branch, snapshot, context, material)
            if (draft is None and interrupted and interrupted.get("execution") is None and (
                    any(interrupted["state"].get(key) != state[key] for key in ("branch", "head", "index", "material"))
                    or (tuple(interrupted["excluded"]) == excluded and interrupted["state"] != state))):
                store.consume(interrupted)
                interrupted = None
            cached = None
            validation = None
            if not args.allow_sensitive:
                try:
                    cached = cache.read_checked()
                    if cached and cached["state"] != state:
                        cache.consume(cached)
                        cached = None
                except (SmartError, OSError):
                    pass
            reused = draft or (cached if not refresh and cached and cached["state"] == state else None)
            if reused is not None:
                problem = session.changed(reused.get("state"), state)
                if problem:
                    store.consume(draft)
                    raise SmartError(f"Saved session is stale and was removed. {problem}")
                payload = json.dumps({"user_guidance": "", "untrusted_repository_data": context})
                check_context(payload, paths, snapshot.staged_paths, context_limit, config[3], False, env_examples=True)
                response = reused.get("plan")
                try:
                    validate(response, json.loads(schema))
                    validation = batch.prepare(response, catalog, bool(snapshot.staged), args.warning_policy)
                    if validation.issues:
                        raise planning.PlanFailure(validation.issues, 0)
                except (SchemaError, planning.PlanFailure) as exc:
                    if draft is not None:
                        store.consume(draft)
                        raise SmartError("The saved plan is invalid and was removed. Reanalyze.") from exc
                    if cached is not None:
                        cache.consume(cached)
                        cached = None
                    validation = None
                if validation is not None and not args.json and not args.presentation.silent:
                    print("Reused the saved plan." if draft is not None else "Reused the cached analysis.")
            if validation is None:
                try:
                    validation, repaired, response = planning.requested_plan(
                        args, config, context, paths, snapshot.staged_paths, analyze, catalog, repairs
                    )
                except planning.PlanFailure as exc:
                    if not interactive:
                        raise
                    print(f"Error: {exc}", file=sys.stderr, flush=True)
                    args.presentation.remark("backend_failure")
                    answer = ui.ask("[R] Reanalyze  [S] Single-group smart add  [Q] Cancel [Q]: ", "q").lower()
                    if answer == "r":
                        refresh = True
                        continue
                    if answer == "s":
                        add_args = argparse.Namespace(**vars(args))
                        add_args.yes = add_args.all = add_args.interactive = False
                        add_args.paths = []
                        return fallback(repo, add_args)
                    return 130
                if not args.allow_sensitive:
                    try:
                        cache.save(session.plan_record(response, state, excluded, options), cached)
                    except (SmartError, OSError):
                        # A busy worktree, private content, or unwritable metadata
                        # must not keep a valid in-memory plan from being reviewed.
                        pass
            elif reused is not None:
                options = {**reused["options"], "maximum": maximum}
            groups, ungrouped = validation.groups, validation.ungrouped
        original = {group.id: (group.message, session.approval(group, state))
                    for group in groups} if state is not None else {}
        if draft is not None:
            try:
                saved = session.restore(draft, groups, original)
            except SmartError as exc:
                store.consume(draft)
                raise SmartError("Saved review decisions are invalid. The draft was removed.") from exc
            if args.session_status:
                print(f"Saved session: ready to resume · {len(saved[0])} selected · "
                      f"{len(saved[1])} skipped · {len(saved[3])} approved")
                print(f"Saved at: {draft['saved_at']}")
                print(ui.clean(f"Saved planning options: {saved_options['backend']} · "
                               f"{saved_options['model'] or 'default model'} · effort {saved_options['effort']}"))
                review_count = sum(group.review and not group.blocked and group.id not in saved[1]
                                   and group.id not in saved[2] for group in saved[0])
                print(f"Groups requiring review: {review_count}")
                if saved_options["maximum"] is not None:
                    print(f"Maximum commits: {saved_options['maximum']}")
                if excluded:
                    print("Excluded paths: " + ", ".join(ui.filename(path) for path in excluded))
                print("Working tree and index match the saved session.")
                return 0

        def save(selection, skipped, approved, explicit):
            if staging.StagePlan.capture(repo, context_limit, excluded) != snapshot or (
                    repo.git("symbolic-ref", "-q", "HEAD", check=False) != branch):
                raise SmartError("Repository changed during review. Reanalyze before saving.")
            record = session.record(groups, response, selection, skipped, approved, original, state, excluded, options,
                                    explicit=explicit)
            record["catalog"] = {ref: {"id": unit.id, "path": unit.path} for ref, unit in catalog.visible.items()
                                 if ref not in catalog.conflicts}
            record["had_staged"] = bool(snapshot.staged)
            store.save(record, previous_draft)

        if snapshot.staged and not staged_exclusions and not any(g.includes_staged for g in groups):
            warnings.append(batch.warning(
                "unassigned-index", "REVIEW_REQUIRED", "repository_state",
                "The plan did not assign the existing index to a first commit.",
                resolution="Review or commit the existing index separately and reanalyze.",
            ))
        grouped_units = {unit.id: unit for unit in visible}
        data = {
            "status": "analysis", "backend": config[0], "ai_usage": args.ai_usage,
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
        selected, skipped, approvals, explicit = saved if saved is not None else (groups, set(), set(), set())
        decisions = batch.plan_decisions(groups, selected, approvals, bool(snapshot.staged), maximum, skipped)
        view = batch_view.PlanView(
            groups, snapshot, visible, withheld=dict(sorted(findings.items())),
            excluded=excluded_paths or excluded, ungrouped={grouped_units[key].path for key in ungrouped},
            warnings=warnings, limit=args.file_list_limit, unit_refs=catalog.ids,
        )
        data["eligibility"] = decisions
        data["execution_approvals"] = sorted(explicit)
        data["warning_acknowledgments"] = sorted(approvals)
        data["withheld_reasons"] = {safe_path(path): reason for path, reason in findings.items()}
        offer_local = bool(withheld and draft is None and not staged_exclusions)
        review_plan = execute and interactive and bool(groups or offer_local)
        if not args.json and not review_plan:
            if not (args.presentation.silent and execute and not interactive) or args.verbose or args.debug:
                view.plan(decisions, verbose=args.verbose or args.debug, approved=approvals, explicit=explicit)
            else:
                view.warning_groups(decisions)
                if warnings:
                    view.summary(decisions)
        if groups and not warnings and not any(group.warnings for group in groups):
            args.presentation.remark("analysis_complete")
        execution_review = None

        def remember(selection, skipped, approvals, explicit, publish):
            nonlocal execution_review, push
            execution_review = selection, skipped, approvals, explicit
            push = publish

        if review_plan:
            selected, approvals = batch_view.approve(
                repo, groups, view, maximum, style=args.navigation_style,
                verbose=args.verbose or args.debug, diff=args.diff_preferences, saved=saved,
                save=save if response is not None and not args.allow_sensitive else None, on_execute=remember,
                local=offer_local, publish=push,
            )
            if selected == "r":
                draft = None
                refresh = True
                continue
            if selected == "saved":
                print("Session saved for this worktree. Use git sm --resume to continue.")
                return 0
            if selected == "q":
                data.update(status="cancelled")
                if args.json:
                    print(json.dumps(data))
                else:
                    print("Batch cancelled.\nNo changes were staged or committed by Git Smart.")
                args.presentation.remark("cancelled")
                return 130
            data["groups"].extend({"id": group.id, "units": [], "local_only": True}
                                  for group in groups if group.id in view.local_ids)
        else:
            selected = [group for group in selected if group.id not in skipped]
        break

    can_execute = execute and not staged_exclusions and (bool(groups) or push)
    target, base = None, b""
    if push and view.local_ids:
        info = {"status": "blocked", "remote": remote, "reason": "This plan includes a path withheld from AI."}
        data["publication"] = info
    elif push:
        with external(activity=args.activity, restore_cursor=not args.json):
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
        response = analyze("commit", args, config, plan.context(repo), plan.paths, interactive,
                           regenerating=True, batch_regeneration=True)
        if response["warnings"] or response["concerns"]:
            raise SmartError("Regenerated message requires review. Review the staged diff with git sc.")
        return commit.message(response)

    store = store or session.Store(repo)
    locks.enter_context(store.locked())
    journal = None
    if execution_review is not None:
        _, skipped, _, explicit = execution_review
        decisions = batch.plan_decisions(groups, selected, approvals, bool(snapshot.staged), maximum, skipped)
        data.update(eligibility=decisions, execution_approvals=sorted(explicit),
                    warning_acknowledgments=sorted(approvals))
    if draft is not None and ("eligible" in batch.schedule(selected, approvals, bool(snapshot.staged), maximum).values() or (push and target is not None)):
        if store.read() != draft or staging.StagePlan.capture(repo, context_limit, excluded) != snapshot or (
                repo.git("symbolic-ref", "-q", "HEAD", check=False) != branch):
            raise SmartError(STALE_SESSION)
        # Preserve changes made during the resumed review, including edits and approvals.
        selection = (execution_review if execution_review is not None else saved)[0]
        draft = session.record(groups, response, selection, skipped, approvals, original, state, excluded, saved_options,
                               explicit=explicit) | {
            "catalog": draft["catalog"], "had_staged": draft["had_staged"],
        }
        store.save(draft, store.read())
        journal = recovery.Journal(store, draft)
    code, head, done = execute_groups(repo, args, snapshot, groups, selected, approvals, maximum,
                                     context_limit, branch, data, show_commit_output, regenerate,
                                     journal=journal, publish_target=publication_stamp(target) if push else None,
                                     skipped=skipped, explicit=explicit, local_ids=view.local_ids)
    if code or done:
        store.remove_cache()
        if (journal is None and interrupted and interrupted.get("execution") is None
                and store.read() == interrupted and (repo.revision("HEAD") != snapshot.head
                                                     or repo.index_bytes() != snapshot.index)):
            store.consume(interrupted)
    if not args.json:
        results = Counter(item["status"] for item in data["results"])
        out = view.out
        heading = "Execution complete" if not code else "Execution stopped"
        out.heading(heading, blank=True)
        out.blank()
        metrics = [("Commits created", results["committed"]), ("Groups skipped", results["skipped"]),
                   ("Groups failed", results["failed"])]
        if results["pending"]:
            metrics.append(("Groups pending", results["pending"]))
        if withheld:
            metrics.append(("Withheld paths", len(withheld)))
        out.metrics(metrics)
        for state, label in (("skipped", "Skipped"), ("failed", "Failed"), ("pending", "Pending")):
            items = [item for item in data["results"] if item["status"] == state]
            if items:
                out.heading(label, blank=True)
            for index, item in enumerate(items):
                group = view.by_id[item["id"]]
                out.group_gap(index)
                decision = decisions.get(group.id)
                view.group_heading(group, approved=group.id in explicit, acknowledged=group.id in approvals,
                                   blocked=state == "failed", decision=decision)
                view.selection_status(group, decision, group.id in explicit and state != "failed")
                indent = " " * (view.number_width + 1)
                if item.get("reason") and decision not in ("skipped", "unselected", "dependency", "index", "limit"):
                    reason = item["reason"]
                    out.text(reason[:1].upper() + reason[1:].rstrip(".") + ".", prefix=indent)
                view.group_warnings(group, indent=indent, approved=group.id in approvals,
                                    acknowledged_only=group.id not in explicit)
                if item.get("commit"):
                    out.text(f"Git reported commit {item['commit']}. Review it locally.", prefix=indent)
        for key, label in (("excluded_changes", "Excluded changes"), ("ungrouped", "Ungrouped changes")):
            paths = {item["path"] if isinstance(item, dict) else item for item in data[key]}
            if paths:
                out.heading(label, blank=True)
                for path in sorted(paths):
                    out.text(ui.filename(path), prefix="  ", role="file")
        if data.get("error"):
            print("Error: " + data["error"], file=sys.stderr, flush=True)
    if journal is not None and journal.data is not None and not code and push:
        journal.data["phase"] = "publication"
        journal.write()
    if push:
        if code or withheld or (snapshot.staged and not done):
            info.update(status="blocked", reason=info.get("reason") or
                        "Batch safety checks, interrupted work, or unresolved index prevented publication.")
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
    if journal is not None and journal.data is not None:
        if not code and (not push or info["status"] in ("pushed", "up_to_date", "left_local")):
            store.consume(journal.record)
        else:
            if journal.data["phase"] == "publication":
                journal.failed("Publication", repo)
        if code and not args.json:
            print("Execution checkpoint saved. Use git sm session status, then git sm --resume to recover.")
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


def publication_stamp(target):
    if target is None:
        return None
    return {"remote": target.remote, "ref": target.ref,
            "fingerprint": session.digest([target.remote, target.ref, target.url])}


def resume_execution(repo, args, config, interactive, auto, execute, locks, store, draft,
                     material, schema, excluded, show_commit_output, maximum, remote, push):
    journal = recovery.Journal(store, draft)
    branch = repo.git("symbolic-ref", "-q", "HEAD", check=False)
    problem = ""
    reconciled = False
    snapshot = None
    try:
        if draft["state"]["material"] != material:
            raise SmartError("Material planning settings or worktree identity changed.")
        snapshot = staging.StagePlan.capture(repo, config[2], excluded)
        if excluded_changes(repo, snapshot)[1]:
            raise SmartError("An excluded path is staged.")
        catalog = recovery.catalog(draft, excluded)
        validate(draft["plan"], json.loads(schema))
        validation = batch.prepare(draft["plan"], catalog, draft["had_staged"], args.warning_policy)
        if validation.issues:
            raise SmartError("The saved plan no longer passes validation.")
        groups = validation.groups
        original = {group.id: (group.message, session.approval(group, draft["state"])) for group in groups}
        selected, skipped, approvals, explicit = session.restore(draft, groups, original, executing=True)
        matched, reconciled = journal.reconcile(repo, branch, snapshot)
        by_id = {group.id: group for group in groups}
        queued = journal.data["queue"]
        if (len(set(queued)) != len(queued) or not set(queued) <= by_id.keys()
                or any(by_id[key].blocked or (by_id[key].review and key not in approvals) for key in queued)):
            raise SmartError("The saved execution queue is invalid.")
        prior = set()
        for key in queued:
            if set(by_id[key].depends_on) - prior or (by_id[key].includes_staged and prior):
                raise SmartError("The saved execution order is invalid.")
            prior.add(key)
        current = journal.data["current"] if journal.data["phase"] == "commit" else None
        if current is not None and current not in queued:
            raise SmartError("The pending commit is missing from the execution queue.")
        journal.validate_history(repo, draft["state"]["head"], snapshot)
        remaining_groups = [key for key in queued if key != current
                            and journal.data["results"][key]["status"] != "committed"]
        if any(set(by_id[key].units) - matched.keys() for key in remaining_groups):
            raise SmartError("Remaining staging units cannot be matched uniquely.")
    except (SmartError, SchemaError, ValueError, KeyError, TypeError, AttributeError) as exc:
        problem = str(exc) if isinstance(exc, SmartError) else "The execution checkpoint has an invalid format."

    results = journal.data.get("results", {})
    if not isinstance(results, dict) or not all(isinstance(item, dict) for item in results.values()):
        raise SmartError("Saved execution results are invalid. Review Git state and clear the session.")
    completed = {item["commit"] for item in results.values() if item.get("status") == "committed" and isinstance(item.get("commit"), str)}
    awaiting_push = journal.data.get("phase") == "publication" or (
        bool(journal.data.get("publication")) and bool(completed) and len(completed) == len(journal.data.get("queue", ())))
    failure = journal.data.get("failure") or {}
    if not isinstance(failure, dict):
        failure = {}
    queue = journal.data.get("queue")
    remaining_count = len(queue) - len(completed) if isinstance(queue, list) else 0

    def overview(out):
        out.heading("Completed execution awaiting publication" if awaiting_push else "Previous execution interrupted")
        out.text(f"{len(completed)} completed · {remaining_count} remaining")
        if failure:
            out.text(f"Last failed operation: {failure.get('operation', 'Unknown')}")
            if journal.data.get("current"):
                out.text(f"Group: {journal.data['current']}")
        if snapshot is not None and snapshot.staged:
            out.text("Changes remain staged.")
        if problem:
            out.warning("BLOCKING", problem)
        elif awaiting_push:
            out.text("Use git sm --resume --push to retry publication explicitly.")
        else:
            out.text("Checkpoint validated. Use git sm --resume to continue.")

    if args.session_status or not execute:
        if args.json:
            print(json.dumps({"status": "blocked" if problem else "publication_pending" if awaiting_push else "interrupted",
                              "completed_commits": sorted(completed), "error": problem, "ai_usage": []}))
        else:
            overview(ui.Display())
        return 2 if problem else 0
    if interactive and (not args.resume or not awaiting_push or not args.push or problem):
        with Screens(args.navigation_style, diff=args.diff_preferences) as screens:
            def render(out):
                overview(out)
                actions = [("N", "Start new analysis"), ("D", "Discard saved session"), ("Q", "Cancel")]
                if not problem and not awaiting_push:
                    actions.insert(0, ("R", "Resume verified execution"))
                out.actions(actions)
            answer = screens.ask(render, "Selection [Q]: ", "q").lower()
        if answer == "d":
            store.consume(draft)
            print("Saved session cleared. Git state was retained.")
            return 0
        if answer == "n":
            return None
        if answer != "r" or problem or awaiting_push:
            return 130
    if problem:
        raise SmartError(problem + " Use git sm session clear and reanalyze after reviewing Git state.")
    if awaiting_push and args.push is not True:
        raise SmartError("Local commits are complete. Use git sm --resume --push to authorize publication again.")

    locks.enter_context(store.locked())
    if store.read() != draft or staging.StagePlan.capture(repo, config[2], excluded) != snapshot or (
            repo.git("symbolic-ref", "-q", "HEAD", check=False) != branch):
        raise SmartError("The session or Git state changed after review. Check git sm session status.")
    if reconciled:
        journal.write()
        if not args.json:
            print("Recovered a commit already present in Git history.")
    data = {"status": "complete", "results": [], "warnings": [], "groups": [
        {"id": group.id, "units": [catalog.ids[key] for key in group.units]} for group in groups
    ], "ai_usage": []}
    def no_regeneration(_):
        raise SmartError("Recovered execution requires fresh review of transformed content.")

    if awaiting_push:
        code, head = 0, snapshot.head
        data["results"] = list(journal.data["results"].values())
    else:
        code, head, _ = execute_groups(repo, args, snapshot, groups, selected, approvals, maximum,
                                       config[2], branch, data, show_commit_output, no_regeneration,
                                       journal=journal, recovered=matched, explicit=explicit)
    if not awaiting_push:
        store.remove_cache()
    completed = {item["commit"] for item in journal.data["results"].values() if item["status"] == "committed"}
    wants_publication = awaiting_push or args.push is True or (journal.data["publication"] is not None and args.push is not False)
    if not code and wants_publication:
        journal.data["phase"] = "publication"
        journal.write()
        if args.push is True:
            latest = staging.StagePlan.capture(repo, config[2], excluded)
            _, withheld = batch.filter_units(latest.units, config[3])
            if (withheld or excluded_changes(repo, latest)[1] or
                    recovery.repository_state(repo, branch, latest) != journal.data["expected"]):
                raise SmartError("Publication blocked by repository or sensitive-content checks.")
            saved_target = journal.data["publication"]
            if isinstance(saved_target, dict) and args.remote is None:
                remote = saved_target["remote"]
            with external(activity=args.activity, restore_cursor=not args.json):
                info, target, base = publication_preview(repo, args, remote, head, False)
            if target is not None and journal.data["publication"] is not None and (
                    publication_stamp(target) != journal.data["publication"]):
                raise SmartError("Publication destination differs from the saved checkpoint.")
            outgoing = {line.split(" ", 1)[0] for line in info.get("existing_commits", [])}
            if outgoing - completed:
                raise SmartError("Publication would include commits outside this saved execution. Review and publish separately.")
            if target is None:
                code = 3
            else:
                # An earlier attempt may already have pushed. Only publish this batch's commits.
                try:
                    code = finish_publication(repo, args, info, target, base, head, completed, auto, False, True)
                except KeyboardInterrupt:
                    info.update(status="interrupted", reason="Check the remote before retrying publication.")
                    code = 130
            data["publication"] = info
            if not args.json:
                show_publication(info)
            if not code:
                store.consume(journal.record)
            else:
                journal.failed("Publication", repo)
        else:
            if not args.json:
                print("Local commits complete. Use git sm --resume --push to authorize publication.")
            data["status"] = "publication_pending"
    elif not code:
        store.consume(journal.record)
    if args.json:
        print(json.dumps(data))
    else:
        print(f"{len(completed)} completed commits.")
        if code:
            if data.get("error"):
                print(f"Error: {data['error']}", file=sys.stderr)
            print("Execution checkpoint retained. Use git sm session status.")
    return code
