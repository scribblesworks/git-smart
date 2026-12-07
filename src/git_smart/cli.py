"""Shared command-line workflows."""

import argparse
import json
import os
import sys
import time
from collections import Counter
from copy import deepcopy
from functools import partial
from pathlib import Path

from . import batch, batch_cli, commit, config_cli, effort, planning, session, staging, ui
from .backends import backend
from .activity import Activity
from .config import batch_settings, read_config, reasoning, settings, ui_settings, warning_settings
from .git import Repo, SmartError, decode
from .models import SchemaError, validate
from .personality import MODES, Personality
from .settings_registry import BACKENDS, SETTINGS
from .safety import check_context
from .screens import Screens
from .setup import doctor

ROOT = Path(__file__).resolve().parents[2]


def parser(action):
    options = argparse.ArgumentParser(
        prog="git smart" if action == "batch" else f"git smart-{action}",
        epilog=("Use git sm config to manage settings, git sm doctor to inspect local setup, "
                "or git sm session --help to manage saved drafts.")
        if action == "batch" else None,
    )
    for flag, description in {
        "dry-run": "analyze without changing Git state",
        "json": "write structured results to stdout",
        "verbose": "show repository analysis counts",
        "debug": "show additional redacted diagnostics",
    }.items():
        options.add_argument(f"--{flag}", action="store_true", help=description)
    if action in ("add", "commit"):
        options.add_argument("--yes", action="store_true",
                             help="execute the recommended action if there are no warnings")
    options.add_argument("--backend", choices=(*BACKENDS, "none"))
    options.add_argument("--model")
    options.add_argument("--effort", choices=effort.VALUES, help="reasoning preference for the initial request")
    if action == "batch":
        options.add_argument("--repair-effort", choices=effort.VALUES, help="reasoning preference for plan corrections")
    if action in ("batch", "commit"):
        options.add_argument("--regenerate-effort", choices=effort.VALUES, help="reasoning preference for regenerated messages")
    presentation = options.add_mutually_exclusive_group()
    presentation.add_argument("--personality", choices=MODES, help="set the terminal personality")
    presentation.add_argument("-q", "--quiet", action="store_const", const="silent",
                              dest="personality", help="show essential terminal output")
    for key, setting in SETTINGS.items():
        if not key.startswith("ui.") or key == "ui.personality":
            continue
        if action != "batch" and key == "ui.file_list_limit":
            continue
        kwargs = ({"action": argparse.BooleanOptionalAction} if setting.kind is bool
                  else {"type": int} if setting.kind is int else {"choices": setting.choices})
        options.add_argument("--" + setting.flag, default=None, help=setting.label, **kwargs)
    for flag, dest, value in (("word-diff", "style", "word"), ("no-word-diff", "style", "standard"),
                              ("color", "color", "always"), ("no-color", "color", "never")):
        options.add_argument(f"--{flag}", dest=f"diff_{dest}", action="store_const", const=value,
                             help=f"set diff {dest} to {value}")
    options.add_argument("--allow-sensitive", action="store_true",
                         help="authorize sending input flagged as sensitive")
    if action == "batch":
        batch_cli.add_options(options)
    if action == "review":
        from . import review_cli
        review_cli.add_options(options)
    if action == "add":
        options.add_argument("--all", action="store_true", help="show all groups for selection")
        options.add_argument("--interactive", action="store_true", help="open unit selection before approval")
        options.add_argument("paths", nargs="*", help="starting paths relative to the current directory")
    if action in ("add", "batch"):
        options.add_argument("--exclude", action="append", default=[], metavar="PATH",
                             help="skip a file or directory in analysis and staging (repeatable)")
    if action == "commit":
        options.add_argument("--amend", action="store_true", help="amend HEAD explicitly")
    return options


def analyze(action, args, config, context, paths, interactive, guidance="", *,
            staged_paths=None, repair=False, repair_progress="", regenerating=False,
            batch_regeneration=False):
    name, options, limit, exclusions = config
    if name == "disabled":
        raise SmartError("AI is disabled. Use native git add or git commit, or git sr for deterministic review.")
    schema = json.loads((ROOT / "schemas" / f"smart-{action}.json").read_text())
    prompt = f"smart-{action}-repair.md" if repair else f"smart-{action}.md"
    instruction = (ROOT / "prompts" / prompt).read_text()
    payload = json.dumps({"user_guidance": guidance, "untrusted_repository_data": context},
                         ensure_ascii=True)
    if action == "batch":
        planning.trace(args, "context", repair=repair, payload_bytes=len(payload.encode()),
                       limit_bytes=limit)
    check_context(payload, paths, paths if staged_paths is None else staged_paths,
                  limit, exclusions, args.allow_sensitive, env_examples=action == "batch")
    if args.allow_sensitive:
        print("Warning: sensitive-content override enabled.", file=sys.stderr)
    subject = {"add": "working tree and index", "commit": "staged changes",
               "batch": "working tree and preparing commit plan", "review": "sanitized repository evidence"}[action]
    if not repair and (not args.presentation.silent or args.verbose or args.debug):
        print(f"Analyzing {subject} ({name})…", file=sys.stderr, flush=True)
    if args.verbose or args.debug:
        print(f"Context: {len(payload.encode())} bytes, {len(set(paths))} paths.",
              file=sys.stderr)
    if args.debug:
        print(f"Configured context limit: {limit} bytes.", file=sys.stderr)
    operation = "repair" if repair and action != "review" else "regenerate" if regenerating else action
    requested, explicit = reasoning(args.user_config, name, operation, args,
                                    batch_regeneration=batch_regeneration)
    provider = backend(name, {**options, "resolved_effort": requested})
    control = provider.reasoning(requested)
    if explicit and control.status in ("unknown", "unsupported"):
        print(f"Warning: {name} cannot establish support for requested effort {requested}. "
              "Reasoning is unmanaged for this request.", file=sys.stderr, flush=True)
    response_schema = schema
    if action == "batch":
        valid_ids = context.get("valid_units", [])
        response_schema = planning.constrained_schema(deepcopy(schema), valid_ids)
    if not repair:
        response_schema, instruction = args.presentation.request(response_schema, instruction)
    while True:
        try:
            label = {"add": "Analyzing working tree", "commit": "Generating commit message",
                     "batch": "Preparing commit plan", "review": "Evaluating repository evidence"}[action]
            if repair:
                label = f"Repairing plan ({repair_progress})"
            details = f"Backend: {name}"
            if control.description:
                details += " / " + control.description
            details += f" / timeout: {provider.timeout:g}s"
            start = time.monotonic()
            try:
                with args.activity.run(label, detail=details,
                                       title_detail=control.requested + " (requested)" if control.parameter else "") as update:
                    raw = provider.analyze(
                        instruction + "\n\n" + payload, response_schema,
                        on_retry=lambda attempt, total: update(f"{details} / retry {attempt}/{total}"),
                    )
            finally:
                usage = {
                    "operation": operation, "backend": name, "requested_effort": control.requested,
                    "reasoning_status": control.status, "elapsed_seconds": round(time.monotonic() - start, 3),
                    **provider.metrics,
                }
                if control.parameter:
                    usage["parameter"] = control.parameter
                    usage["parameter_value"] = control.value
                args.ai_usage.append(usage)
                if args.verbose or args.debug or getattr(args, "diagnostics", False):
                    print("AI usage: " + json.dumps(usage), file=sys.stderr, flush=True)
            result = args.presentation.separate(raw)
            with args.activity.run("Validating response"):
                validate(result, schema)
            return result
        except SmartError as exc:
            if action in ("batch", "review") and isinstance(exc, SchemaError):
                raise
            if interactive:
                print("AI request failed or the response was invalid.", file=sys.stderr)
                if ui.ask("[R] Retry  [Q] Cancel [Q]: ", "q").lower() == "r":
                    continue
            raise SmartError(str(exc), code="backend-request", category="backend_errors") from exc


def report(args, data, human):
    if args.json:
        print(json.dumps({**data, "ai_usage": args.ai_usage}, ensure_ascii=True))
    else:
        print(human)


def show_groups(plan, groups, recommended, seeds, show_all, out=None):
    totals = Counter(unit.path for unit in plan.units)
    by_path = {unit.path: unit for unit in plan.units}
    out = out or ui.Display()
    out.heading("Proposed staging groups", blank=True)
    out.text(ui.count_label(len(groups), "logical change group"))
    if plan.staged_paths:
        out.text(", ".join(ui.filename(path) for path in plan.staged_paths), prefix="Currently staged: ")
    numbers = {key: number for number, key in enumerate(groups, 1)}
    number_width = len(f"[{len(groups)}]")
    indent = " " * (number_width + 1)
    for number, group in enumerate(groups.values(), 1):
        selected = set(group["units"])
        counts = Counter(unit.path for unit in plan.units if unit.id in selected)
        marker = " (recommended)" if group["id"] == recommended else ""
        out.group_gap(number - 1)
        out.group_heading(number, group["description"] + marker, width=number_width)
        if marker or show_all:
            for path, count in counts.items():
                outside = seeds and not any(
                    seed == "." or path == seed or path.startswith(seed + "/") for seed in seeds
                )
                unit = by_path[path]
                if count < totals[path]:
                    detail = f" ({count} of {ui.count_label(totals[path], 'hunk')})"
                elif unit.kind == "new":
                    detail = " (new)"
                elif b"\ndeleted file mode " in unit.patch:
                    detail = " (deleted)"
                else:
                    detail = " (full file)"
                out.text(ui.filename(path) + detail + (" [outside starting paths]" if outside else ""),
                         prefix=indent, role="file")
            for dependency in group["depends_on"]:
                out.text(f"[{numbers[dependency]}] {groups[dependency]['description']}",
                         prefix=indent + "Depends on ", role="dependency")
            out.text(group["reasoning"], prefix=indent)
    out.blank()


def pick_units(repo, plan, ids, screens):
    chosen = set(ids)
    while True:
        def render(out):
            out.heading("Select hunks")
            for index, unit in enumerate(plan.units, 1):
                mark = "x" if unit.id in chosen else " "
                out.text(f"{ui.filename(unit.path)} ({unit.kind})", prefix=f"[{mark}] {index}. ")
            out.text("Enter a number to toggle it or D followed by a number to inspect it.")
        answer = screens.ask(render, "Selection [Enter to apply, Q to cancel]: ", "")
        if answer.lower() == "q":
            return None
        if not answer:
            return chosen
        parts = answer.split()
        try:
            index = int(parts[-1]) if len(parts[-1]) < 6 else 0
        except ValueError:
            continue
        if not 1 <= index <= len(plan.units):
            continue
        if len(parts) == 2 and parts[0].lower() == "d":
            unit = plan.units[index - 1]
            ui.review_diff(screens, repo, ui.selected_diff(unit.preview if unit.kind != "new" else b"",
                                                           (unit,) if unit.kind == "new" else ()),
                           f"Selected unit · {ui.filename(unit.path)}")
        elif len(parts) == 1:
            chosen.symmetric_difference_update({plan.units[index - 1].id})


def local_paths(repo, values):
    origin = repo.root / os.environ["GIT_PREFIX"] if "GIT_PREFIX" in os.environ else Path.cwd()
    paths = [os.path.relpath(origin / path, repo.root) for path in values]
    if any(path == ".." or path.startswith("../") for path in paths):
        raise SmartError("Starting and excluded paths must be inside the repository.")
    return paths


def smart_add(repo, args, config, interactive):
    limit = config[2]
    seeds = local_paths(repo, args.paths)
    excluded = tuple(dict.fromkeys(local_paths(repo, args.exclude)))
    seeds = [seed for seed in seeds if not any(
        path == "." or seed == path or seed.startswith(path + "/") for path in excluded
    )]
    while True:
        with args.activity.run("Inspecting working tree"):
            plan = staging.StagePlan.capture(repo, limit, excluded)
        if not plan.units:
            report(args, {"status": "empty"}, "No unstaged changes to analyze.")
            args.presentation.remark("nothing")
            return 1
        paths = [*plan.staged_paths, *(unit.path for unit in plan.units)]
        result = analyze("add", args, config, plan.context(seeds), paths, interactive,
                         staged_paths=plan.staged_paths)
        groups = staging.select_groups(result, plan.units)
        recommended = result["recommended"]
        warnings = list(result["warnings"])
        if result["staged_unrelated"]:
            warnings.append("Existing staged changes appear to contain unrelated concerns.")
        ambiguous = set(result["ambiguous"])
        if ambiguous:
            warnings.append("Some units may contain adjacent, inseparable changes. Review whole units or use git add -p manually.")
        if not args.json and not interactive:
            if not (args.presentation.silent and args.yes and not args.dry_run):
                show_groups(plan, groups, recommended, seeds, args.all)
            for warning in warnings:
                ui.Display().warning("REVIEW_REQUIRED", warning)
        if groups and not warnings:
            args.presentation.remark("analysis_complete")
        data = {"status": "analysis", "analysis": result, "warnings": warnings,
                "starting_paths": seeds, "staged_paths": plan.staged_paths,
                "units": [{"id": u.id, "path": u.path, "kind": u.kind} for u in plan.units]}
        if args.dry_run or not (interactive or args.yes):
            if args.json:
                print(json.dumps({**data, "ai_usage": args.ai_usage}))
            return 0
        group = groups.get(recommended)
        chosen = set(group["units"]) if group else set()
        if args.yes:
            if not group or warnings or group["depends_on"]:
                raise SmartError("Automatic staging requires a recommendation without warnings or dependencies.")
        else:
            with Screens(args.navigation_style, diff=args.diff_preferences) as screens:
                while True:
                    def render(out):
                        show_groups(plan, groups, recommended, seeds, args.all, out)
                        for warning in warnings:
                            out.warning("REVIEW_REQUIRED", warning)
                        out.actions((("D", "Inspect diff"), ("H", "Select hunks"),
                                     ("R", "Reanalyze changes"), ("Q", "Cancel")))
                        out.text("Enter a group number to stage it after confirmation.")
                    answer = screens.ask(render, "Selection [Q]: ", "q").lower()
                    if answer in ("r", "q"):
                        break
                    if answer == "d":
                        patch = staging.selected_patch(unit for unit in plan.units if unit.id in chosen)
                        additions = [unit for unit in plan.units if unit.id in chosen and unit.kind == "new"]
                        ui.review_diff(screens, repo, ui.selected_diff(patch, additions), "Proposed staging changes")
                        continue
                    if answer.isdecimal() and len(answer) < 6 and 1 <= int(answer) <= len(groups):
                        group = list(groups.values())[int(answer) - 1]
                        chosen = set(group["units"])
                    elif answer not in ("h", "y"):
                        continue
                    if answer == "h" or args.interactive:
                        refined = pick_units(repo, plan, chosen, screens)
                        if refined is None:
                            continue
                        chosen = refined
                    if not chosen:
                        continue

                    def confirmation(out):
                        out.heading("Selected units")
                        for unit in plan.units:
                            if unit.id in chosen:
                                out.text(f"{ui.filename(unit.path)} ({unit.kind})", prefix="  ", role="file")
                        if group and group["depends_on"]:
                            out.warning("REVIEW_REQUIRED", "The selected group has prerequisites.")
                        if chosen & ambiguous:
                            out.warning("REVIEW_REQUIRED", "The selection includes ambiguous whole units.")
                    if screens.ask(confirmation, "Stage these units? [y/N]: ", "n").lower() == "y":
                        break
            if answer == "q":
                args.presentation.remark("cancelled")
                return 130
            if answer == "r":
                continue
        with args.activity.run("Validating and staging patch"):
            staging.stage(repo, plan, chosen, limit)
        data.update(status="staged", staged_units=sorted(chosen))
        totals = Counter(unit.path for unit in plan.units)
        selected = Counter(unit.path for unit in plan.units if unit.id in chosen)
        full = sum(count == totals[path] for path, count in selected.items())
        partial = sum(count for path, count in selected.items() if count != totals[path])
        report(args, data, ui.color("Staged " + ui.count_label(len(chosen), "unit") + ".", 32)
               + f" {ui.count_label(full, 'full file')}, {ui.count_label(partial, 'partial hunk')}.")
        args.presentation.remark("partial_stage" if partial else "stage_success")
        return 0


def show_commit_output(result, *, silent=False):
    if result.stdout and (not silent or result.returncode):
        print(ui.clean(decode(result.stdout)), end="")
    if result.stderr:
        print(ui.clean(decode(result.stderr)), file=sys.stderr, end="")


def smart_commit(repo, args, config, interactive):
    guidance = ""
    regenerating = False
    while True:
        with args.activity.run("Inspecting staged changes"):
            plan = commit.CommitPlan.capture(repo, args.amend)
        if not plan.diff and not args.amend:
            report(args, {"status": "empty"}, "Nothing is staged. Use git sa or git add.")
            args.presentation.remark("nothing")
            return 1
        response = analyze("commit", args, config, plan.context(repo), plan.paths,
                           interactive, guidance, regenerating=regenerating)
        proposed = commit.message(response)
        warnings = [*response["warnings"], *response["concerns"]]
        if plan.published:
            warnings.append("A remote-tracking branch contains HEAD.")
        data = {"status": "analysis", "message": proposed, "analysis": response,
                "warnings": warnings}
        def render_message(out, show_message=True):
            if show_message:
                out.heading("Proposed commit message", blank=True)
                out.raw(proposed)
            for warning in warnings:
                out.warning("REVIEW_REQUIRED", warning)

        if not args.json and not interactive:
            render_message(ui.Display(), not (args.presentation.silent and args.yes and not args.dry_run))
        if not warnings:
            args.presentation.remark("analysis_complete")
        if args.dry_run or not (interactive or args.yes):
            if args.json:
                print(json.dumps({**data, "ai_usage": args.ai_usage}))
            return 0
        if args.yes and warnings:
            raise SmartError("Automatic commit is disabled when warnings are present.")
        if interactive:
            with Screens(args.navigation_style, diff=args.diff_preferences) as screens:
                notice = ""
                while True:
                    def render(out):
                        render_message(out)
                        if notice:
                            out.text(notice)
                        option = ("C", "Continue despite warnings") if warnings else ("Y", "Commit")
                        out.actions((option, ("E", "Edit commit message"), ("R", "Regenerate message"),
                                     ("D", "Inspect diff"), ("Q", "Cancel")))
                    answer = screens.ask(render, "Selection [Q]: ", "q").lower()
                    notice = ""
                    if answer == "q":
                        break
                    if answer == "r":
                        guidance = screens.ask(render_message, "Additional guidance (optional): ", "")
                        break
                    if answer == "d":
                        ui.review_diff(screens, repo, decode(plan.diff), "Currently staged changes")
                    if answer == "e":
                        try:
                            proposed = commit.validate_message(ui.edit(repo, proposed, screens=screens))
                        except SmartError as exc:
                            notice = str(exc)
                    if answer == ("c" if warnings else "y"):
                        break
            if answer == "q":
                print("Commit cancelled.")
                args.presentation.remark("cancelled")
                return 130
            if answer == "r":
                regenerating = True
                continue
        output = None if args.json else partial(show_commit_output, silent=args.presentation.silent)
        head, actual = ui.create_commit(args.activity, repo, plan, proposed, output=output,
                                        status="Creating commit…" if not args.json and not args.presentation.silent else "")
        data.update(status="committed", commit=head, message=actual)
        report(args, data, ui.color(f"Commit confirmed: {head[:12]}", 32))
        args.presentation.remark("commit_success")
        return 0


def main(action):
    if action == "batch" and sys.argv[1:2] == ["doctor"]:
        return doctor(sys.argv[2:])
    if action == "batch" and sys.argv[1:2] == ["config"]:
        return config_cli.main(sys.argv[2:])
    session_status = False
    if action == "batch" and sys.argv[1:2] == ["session"]:
        sub = argparse.ArgumentParser(prog="git smart session", description="Manage the saved draft for this worktree.")
        sub.add_argument("operation", choices=("status", "clear"))
        operation = sub.parse_args(sys.argv[2:]).operation
        if operation == "clear":
            try:
                cleared = session.Store(Repo()).clear()
                print("Saved session cleared." if cleared else "No saved session for this worktree.")
                return 0
            except (SmartError, OSError):
                print("Error: Could not clear the saved session. Check the repository and permissions.", file=sys.stderr)
                return 2
        session_status = True
    options = parser(action)
    args = options.parse_args(["--resume", "--dry-run", "--no-push"] if session_status else None)
    if action == "batch":
        args.session_status = session_status
    if action == "add" and args.yes and (args.all or args.interactive):
        options.error("--yes cannot be combined with --all or --interactive")
    if action == "batch":
        if args.max_commits is not None and args.max_commits < 1:
            options.error("--max-commits requires a positive integer")
        if args.repair_attempts is not None and not 0 <= args.repair_attempts <= 5:
            options.error("--repair-attempts requires a number from 0 to 5")
    terminal = sys.stdin.isatty() and sys.stdout.isatty() and not args.json
    interactive = terminal and not (getattr(args, "yes", False) or args.dry_run)
    args.presentation = Personality()
    args.ai_usage = []
    try:
        user_config = read_config()
        args.user_config = user_config
        appearance = ui_settings(args, user_config)
        args.presentation = Personality(appearance["personality"], appearance["personality_source"],
                                        terminal=terminal, frequency=appearance["personality_frequency"],
                                        write=ui.remark)
        args.activity = Activity(appearance, enabled=terminal)
        args.navigation_style = appearance["navigation_style"]
        args.diff_preferences = {key.removeprefix("diff."): value for key, value in appearance.items()
                                 if key.startswith("diff.")}
        config = settings(action, args, user_config)
        with args.activity.run("Inspecting repository"):
            repo = Repo()
        if action == "review":
            from . import review_cli
            return review_cli.run(repo, args, config, interactive, analyze)
        if action == "batch":
            args.warning_policy = warning_settings(user_config)
            args.file_list_limit = appearance["file_list_limit"]
            return batch_cli.run(repo, args, config, interactive, analyze=analyze,
                                 local_paths=local_paths,
                                 show_commit_output=partial(show_commit_output, silent=args.presentation.silent),
                                 defaults=batch_settings(user_config),
                                 fallback=lambda repo, options: smart_add(
                                     repo, options, settings("add", options, user_config), True))
        return {"add": smart_add, "commit": smart_commit}[action](
            repo, args, config, interactive
        )
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        args.presentation.remark("cancelled")
        return 130
    except (SmartError, OSError) as exc:
        error = str(exc) if isinstance(exc, SmartError) else "A required file or executable could not be accessed."
        if args.json:
            data = {"status": "error", "error": error}
            if action == "batch":
                data["warnings"] = [batch.warning(
                    getattr(exc, "code", "repository-access"), "BLOCKING",
                    getattr(exc, "category", "repository_state"), error,
                )]
            if isinstance(exc, planning.PlanFailure):
                data["validation"] = [item.as_dict() for item in exc.issues]
                data["repair_attempts"] = exc.attempts
            print(json.dumps({**data, "ai_usage": args.ai_usage}))
        print(f"Error: {error}", file=sys.stderr, flush=True)
        event = {"backend_errors": "backend_failure", "patch_validation": "patch_failure",
                 }.get(getattr(exc, "category", ""))
        if event:
            args.presentation.remark(event)
        return 2
