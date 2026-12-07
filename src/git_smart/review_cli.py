"""Repository review, explicit remediation, and review checkpoints."""

import json
import os
import re
import sys
from collections import Counter
from dataclasses import asdict
from pathlib import Path

from . import review, review_changes, session, ui
from .config import effective
from .git import SmartError, decode
from .settings_registry import BACKEND_LABELS, PRIVACY_KEYS, persistent
from .screens import Screens

REVIEW_FILE = "git-smart-review.json"
STANDARDS = {"asd-ste100": "ASD-STE100 principles", "plain": "Plain technical English",
             "project": "Existing project style"}
CORE_DOCUMENTS = {"README.md", "AGENTS.md"}
NEW_DOCUMENTS = CORE_DOCUMENTS | {"CONTRIBUTING.md", "SECURITY.md", "CHANGELOG.md"}


def add_options(options):
    for flag in ("privacy", "portability", "docs", "public-ready", "fix", "resume"):
        options.add_argument("--" + flag, action="store_true")
    options.add_argument("--history", action="store_true", default=None, help="scan bounded locally reachable history")
    options.add_argument("--committed", action="store_true", help="review tracked HEAD blobs without offering application")
    options.add_argument("--exclude", action="append", default=[], metavar="PATTERN", help="exclude a tracked path glob")
    options.add_argument("--writing-standard", choices=tuple(STANDARDS))
    options.add_argument("--no-writing-review", action="store_false", dest="writing_review", default=None)
    options.add_argument("--missing-only", action="store_true", help="propose missing documentation and support files only")
    options.add_argument("--session-status", action="store_true", help="validate the saved review without AI")
    options.add_argument("--clear-session", action="store_true", help="remove the saved review for this worktree")


def saved_schema(value):
    return (isinstance(value, dict) and value.get("version") == 1
            and isinstance(value.get("findings"), list) and isinstance(value.get("approved"), list)
            and isinstance(value.get("scope"), dict) and isinstance(value.get("fingerprint"), str))


def privacy_settings(config):
    return tuple(sorted({item for key in PRIVACY_KEYS for item in persistent(config, f"review.privacy.{key}")[0]
                         if 2 <= len(item) <= 512}))


def settings(args):
    config = args.user_config
    focused = [category for category in ("privacy", "portability", "docs") if getattr(args, category)]
    profile = "public-ready" if args.public_ready else "focused" if focused else effective(config, "review.profile")[0]
    categories = sorted(review.CATEGORIES.get(profile, set()) | set(focused))
    if args.missing_only:
        profile, categories = "missing files", ["docs", "hygiene"]
    return {
        "profile": profile, "categories": categories, "committed": args.committed,
        "excluded": sorted(set(persistent(config, "review.exclude")[0]) | set(args.exclude)),
        "history": not args.missing_only and effective(config, "review.history", args.history)[0],
        "writing_review": effective(config, "review.documentation.writing_review", args.writing_review)[0],
        "standard": effective(config, "review.documentation.writing_standard", args.writing_standard)[0],
        "maximum": persistent(config, "review.file_limit")[0], "file_bytes": persistent(config, "review.file_bytes")[0],
        "history_limit": persistent(config, "review.history_limit")[0],
        **({"missing_only": True} if args.missing_only else {}),
    }


def private(text, identifiers):
    return any(next(review.signals(line, identifiers), None) is not None for line in text.splitlines())


def redacted_diff(value, identifiers):
    """Mask identifiers in the display copy before a configured pager sees it."""
    for expression in (review.SECRET, review.CREDENTIAL_ASSIGNMENT, review.HOME, review.EMAIL,
                       review.INTERNAL, review.PRIVATE_URL):
        value = expression.sub("[withheld]", value)
    for identifier in sorted(identifiers, key=len, reverse=True):
        value = re.sub(re.escape(identifier), "[withheld]", value, flags=re.I)
    return value


def instructions(config, identifiers):
    configured = persistent(config, "review.documentation.instructions_file")[0]
    if not configured:
        return ""
    path = Path(configured).expanduser()
    if not path.is_absolute():
        raise SmartError("Writing instructions must use a trusted absolute local path.")
    try:
        text, _ = review.working_file(path.parent, path.name, 4096)
    except OSError as exc:
        raise SmartError("Could not read the configured writing instructions safely.") from exc
    if text is None or private(text, identifiers):
        raise SmartError("Writing instructions were withheld because of their format, size or sensitive content.")
    return text


def documentation_stub(repo, target, evidence):
    """Build a conservative useful document from verified tracked manifests."""
    project = repo.root.name
    names = sorted(evidence)
    if not names:
        return ""
    verified = []
    pytest = False
    package = evidence.get("package.json")
    if package:
        try:
            data = json.loads(package)
            if isinstance(data.get("name"), str):
                project = data["name"]
            scripts = data.get("scripts", {})
            if isinstance(scripts, dict):
                if "test" in scripts:
                    verified.append("Run the test script with `npm test`.")
                if "build" in scripts:
                    verified.append("Run the build script with `npm run build`.")
                if "start" in scripts:
                    verified.append("Start the project with `npm start`.")
        except (ValueError, AttributeError):
            pass
    if "pyproject.toml" in evidence:
        import tomllib
        try:
            data = tomllib.loads(evidence["pyproject.toml"])
            info = data.get("project", {})
            project = info.get("name", project)
            if "requires-python" in info:
                verified.append("Use a Python version that meets `" + info["requires-python"] + "`.")
            for name, entry in list(info.get("scripts", {}).items())[:8]:
                verified.append(f"The package defines the `{name}` command in `pyproject.toml`.")
            pytest = "pytest" in data.get("tool", {})
        except (ValueError, AttributeError, TypeError):
            pass
    if pytest:
        verified.append("The test runner configuration is in `pyproject.toml`.")
    if "Cargo.toml" in evidence:
        verified += ["Install the Rust toolchain required by `Cargo.toml`.",
                     "Build with `cargo build`. Run tests with `cargo test`."]
    if "go.mod" in evidence:
        verified += ["Use the Go version specified in `go.mod`.", "Run package tests with `go test ./...`."]
    if not isinstance(project, str):
        project = "Project"
    if target == "README.md":
        intro = f"# {project}\n\n"
        headings = ("Project files", "Build and verification")
    else:
        intro = "# Repository guidance\n\nUse the tracked manifests and source files as evidence for changes.\n\n"
        headings = ("Repository layout", "Development and verification")
    lines = [intro, f"## {headings[0]}\n\n", *[f"- `{path}`\n" for path in names[:12]]]
    if verified:
        lines += [f"\n## {headings[1]}\n\n", *[f"- {line}\n" for line in verified]]
    return "".join(lines)


def candidate_context(findings, texts):
    """Export fixed labels only. Never include a withheld path, line, or literal."""
    for finding in findings:
        if (finding.commit or finding.edits or finding.title not in
                ("Possible private endpoint", "Possible personal contact", "Potential credential")):
            continue
        lines = texts.get(finding.path, "").splitlines()
        if not 0 < finding.line <= len(lines):
            continue
        line = lines[finding.line - 1]
        if finding.title == "Potential credential" and review.STRONG_CREDENTIAL.search(line):
            continue
        signal = {"Possible private endpoint": "endpoint", "Possible personal contact": "email",
                  "Potential credential": "credential"}[finding.title]
        if signal != "credential" and any(
                number != finding.line and any(check == signal for check, *_ in review.signals(value, ()))
                for number, value in enumerate(lines, 1)):
            continue
        before = lines[max(0, finding.line - 3):finding.line - 1]
        example = any(re.match(r"\s*(?:#+\s*)?(?:example|sample|mock|fixture|test data)\s*[:\-]",
                               item, re.I) for item in before)
        assertion = bool(re.match(r"\s*(?:assert\b|self\.assert\w+\()", line))
        if not (example or assertion):
            continue
        yield finding, {
            "kind": {"Possible private endpoint": "endpoint", "Possible personal contact": "contact",
                     "Potential credential": "credential assignment"}[finding.title],
            "role": "documentation" if Path(finding.path).suffix.lower() in (".md", ".rst") else "source or configuration",
            "explicit_example_label": example,
            "assertion": assertion,
        }


def build_context(evidence, missing, scope, limit, custom, candidates=()):
    context = {"staged_diff": "", "scope": scope["categories"], "writing_standard": scope["standard"],
               "writing_review": scope["writing_review"], "writing_instructions": custom,
               "files": [], "missing_documents": [], "privacy_candidates": []}
    if scope.get("missing_only"):
        context["missing_only"] = True
    catalog = {}
    candidate_catalog = {}
    for number, (finding, metadata) in enumerate(candidates, 1):
        ref = f"C{number:04}"
        candidate = {"id": ref, **metadata}
        if len(json.dumps(context | {"privacy_candidates": [*context["privacy_candidates"], candidate]})) > limit // 4:
            break
        context["privacy_candidates"].append(candidate)
        candidate_catalog[ref] = finding
    paths = sorted(evidence, key=lambda name: (name.casefold() not in review.EVIDENCE_NAMES, "/" in name, name))
    for index, path in enumerate(paths, 1):
        text = evidence[path]
        if len(text) > 12000:
            continue
        ref = f"F{index:04}"
        item = {"id": ref, "path": path, "content": text}
        if len(json.dumps(context | {"files": [*context["files"], item]}).encode()) > limit - 1500:
            continue
        context["files"].append(item)
        catalog[ref] = (path, text)
    if context["files"]:
        for index, path in enumerate(missing, 1):
            ref = f"NEW{index}"
            context["missing_documents"].append({"id": ref, "path": path, "required": path in CORE_DOCUMENTS})
            catalog[ref] = (path, None)
    return context, catalog, candidate_catalog


def classified_candidates(response, catalog):
    seen, dismissed = set(), set()
    for item in response["candidate_classifications"]:
        ref = item["id"]
        if ref in seen or ref not in catalog:
            raise SmartError("AI review returned an unknown or repeated privacy candidate.")
        seen.add(ref)
        finding = catalog[ref]
        # The backend can never dismiss credential detections, explicit
        # profile matches, or findings with already validated local fixes.
        if finding.title != "Potential credential" and item["classification"] in ("synthetic", "intentional"):
            dismissed.add(finding.id)
    return dismissed


def proposed(response, catalog, identifiers, scope):
    accepted = []
    seen = set()
    created = set()
    for item in response["findings"]:
        if item["writing_only"] and not scope["writing_review"]:
            continue
        if item["category"] not in scope["categories"] or (
                item["file"] and item["file"] not in catalog):
            raise SmartError("AI review returned a finding outside the supplied scope.")
        fields = (item["title"], item["explanation"], item["action"])
        if not all(field.strip() for field in fields[:2]) or any(private(field, identifiers) for field in fields):
            raise SmartError("AI review returned unsafe or incomplete finding text.")
        edits = []
        used = set()
        for entry in item["edits"]:
            target = catalog.get(entry["file"])
            if not target or entry["file"] in used:
                raise SmartError("AI review returned an unknown or repeated edit target.")
            used.add(entry["file"])
            path, old = target
            if not review_changes.supports(path) or private(entry["new"], identifiers):
                raise SmartError("AI review returned a protected path or sensitive edit.")
            if old is None:
                if entry["old"] or path not in NEW_DOCUMENTS or path in created:
                    raise SmartError("AI review returned an unsupported file creation.")
                new = entry["new"]
                if not re.match(r"\s*# \S[^\n]*\n\s*\S", new):
                    raise SmartError("A proposed document must include a Markdown title and body.")
                created.add(path)
            else:
                if scope.get("missing_only"):
                    raise SmartError("Missing-only review cannot edit existing files.")
                if not entry["old"] or old.count(entry["old"]) != 1:
                    raise SmartError("An AI edit does not uniquely match the reviewed file.")
                new = old.replace(entry["old"], entry["new"], 1)
            if not new.strip() or new == old or len(new.encode()) > scope["file_bytes"]:
                raise SmartError("AI review returned an empty, unchanged or oversized edit.")
            if path.endswith(".toml"):
                import tomllib
                try:
                    tomllib.loads(new)
                except ValueError as exc:
                    raise SmartError("AI review returned invalid TOML.") from exc
            edits.append(review.Edit(path, old, new))
        path = catalog[item["file"]][0] if item["file"] else ""
        if scope.get("missing_only") and not edits:
            continue
        key = (item["category"], path, tuple((edit.path, edit.after) for edit in edits)
               or tuple(field.casefold().strip() for field in fields))
        if key in seen:
            continue
        seen.add(key)
        accepted.append(review.Finding(item["category"], item["severity"], *fields[:2], path,
                                       source="AI-assisted review", action=fields[2], edits=edits))
    return accepted


def observation(repo, texts, scope):
    return session.digest([repo.revision("HEAD").hex(), repo.git("ls-files", "--stage", "-z").hex(), scope,
                           {path: session.checksum(text.encode()) for path, text in texts.items()}])


def correlate(findings, assisted):
    """Keep local facts when AI supplies a concrete fix for the same documentation gap."""
    missing = {finding.path: finding for finding in findings
               if finding.category == "docs" and finding.title.startswith("Missing ") and not finding.edits}
    merged = set()
    for proposal in assisted:
        if proposal.category != "docs":
            continue
        covered = [missing[edit.path] for edit in proposal.edits if edit.before is None and edit.path in missing]
        if covered:
            if any(local.severity == "REVIEW_REQUIRED" for local in covered):
                proposal.severity = "REVIEW_REQUIRED"
            proposal.explanation = covered[0].explanation + " " + proposal.explanation
            proposal.source = "Local scan and AI-assisted review"
            merged.update(local.path for local in covered)
    return [finding for finding in findings if missing.get(finding.path) is not finding
            or finding.path not in merged] + assisted


def saved_findings(findings, identifiers):
    rows = []
    for finding in findings:
        row = asdict(finding)
        row["id"] = finding.id
        row["edits"] = [{"path": edit.path, "before_hash": session.checksum(
            None if edit.before is None else edit.before.encode()), "after": edit.after}
            for edit in finding.edits]
        if any(private(edit.after, identifiers) for edit in finding.edits):
            raise SmartError("A proposed replacement includes private content and cannot be saved.")
        rows.append(row)
    return rows


def restore(repo, record, texts, fingerprint, limit):
    interrupted = set(record.get("applying", []))
    if fingerprint != record["fingerprint"] and not interrupted:
        raise SmartError("Repository review changed. Clear the saved review and start again.")
    findings = []
    approvals = set(record["approved"])
    for row in record["findings"]:
        fields = dict(row)
        key = fields.pop("id")
        edits = []
        matches = []
        for edit in fields.pop("edits"):
            path = edit["path"]
            if not review_changes.supports(path):
                raise SmartError("A saved edit targets a protected path.")
            before = texts.get(path)
            try:
                current, _ = review.working_file(repo.root, path, limit)
            except FileNotFoundError:
                current = None
            except OSError as exc:
                raise SmartError("A saved target cannot be read safely.") from exc
            original = session.checksum(None if current is None else current.encode()) == edit["before_hash"]
            if fields["state"] in ("applied", "resolved") or key in interrupted:
                matches.append(current == edit["after"])
                if current == edit["after"]:
                    continue
            if not original:
                raise SmartError("A proposed target changed. Review the working tree before resuming.")
            edits.append(review.Edit(path, before, edit["after"]))
        if key in interrupted and any(matches):
            fields["state"] = "applied" if all(matches) else "partially applied"
            approvals.discard(key)
        finding = review.Finding(**fields, edits=edits)
        if fields["state"] not in ("applied", "resolved", "partially applied") and finding.id != key:
            raise SmartError("Saved finding content differs from the approved review.")
        findings.append(finding)
    if interrupted and fingerprint != record["fingerprint"]:
        # An interrupted write must never carry approvals into changed content.
        approvals.clear()
        for finding in findings:
            if finding.state not in ("applied", "resolved", "partially applied"):
                finding.edits.clear()
        if not any(item.state in ("applied", "resolved", "partially applied") for item in findings):
            raise SmartError("Interrupted remediation cannot be matched to the current repository.")
    return findings, approvals


def change_exception(finding, *, global_scope=False, remove=False):
    from . import config_file
    from .config import config_path

    path = config_path()
    contents, identity = config_file.load(path)
    values = persistent(config_file.validate(contents), "review.privacy.exceptions")[0]
    if remove:
        updated_values = [value for value in values if value not in (finding.exception, finding.global_exception)]
    else:
        key = finding.global_exception if global_scope else finding.exception
        updated_values = values if key in values else [*values, key]
    if updated_values != values:
        updated = config_file.update(contents, "review.privacy.exceptions", updated_values)
        config_file.save(path, contents, identity, updated, create=True)
    finding.state = "outstanding" if remove else "accepted exception"


def manual_reason(finding):
    if finding.commit:
        return "A working-tree patch cannot remove a historical occurrence."
    if "credential" in finding.title.lower():
        return "Credential verification, revocation, and replacement require the owner."
    if finding.title == "License not detected":
        return "A maintainer must choose the license."
    if finding.title.startswith("Missing "):
        return "There was insufficient safe repository evidence to propose this file."
    if finding.source == "AI-assisted review":
        return "The analysis supplied no validated replacement."
    return "No safe replacement could be derived from the available repository evidence."


def show_evidence(out, finding, text, identifiers):
    if not text or not finding.line:
        return
    lines = text.splitlines()
    if finding.line > len(lines):
        return
    out.heading("Local evidence", blank=True)
    if any(re.fullmatch(r"\s*-----BEGIN [A-Z ]*PRIVATE KEY-----\s*", line) for line in lines):
        out.text("Context withheld because the file may contain private key material.", prefix="  ")
        return
    for number in range(max(1, finding.line - 2), min(len(lines), finding.line + 2) + 1):
        value = lines[number - 1]
        if review.SECRET.search(value) or review.CREDENTIAL_ASSIGNMENT.search(value):
            value = "[credential-like line withheld]"
        else:
            value = redacted_diff(value, identifiers)
        out.text(ui.clean(value[:240]), prefix=f"  {'>' if number == finding.line else ' '} {number}: ", role="file")


def render_finding(out, finding, number, approved):
    skipped = finding.state == "skipped"
    status = ("skipped" if skipped else "blocked" if finding.severity == "BLOCKING" else "approved" if approved
              else "review" if finding.severity == "REVIEW_REQUIRED" else "")
    out.group_heading(number, finding.title, status=status)
    if finding.path:
        suffix = f":{finding.line}" if finding.line else (
            " (new)" if any(edit.path == finding.path and edit.before is None for edit in finding.edits) else "")
        out.text(ui.filename(finding.path) + suffix, prefix="    ", role="file")
    for edit in finding.edits:
        if edit.path != finding.path:
            suffix = " (new)" if edit.before is None else ""
            out.text(ui.filename(edit.path) + suffix, prefix="    ", role="file")
    if approved or skipped:
        out.selection_badge(skipped=skipped, approved=approved)
    if finding.path or finding.edits or approved or skipped:
        out.blank()
    out.warning(finding.severity, finding.explanation, indent="    ", approved=approved)
    if finding.commit:
        out.text(f"Commit {finding.commit}", prefix="    ", role="file")
    out.text(finding.source, prefix="    ", role="file")
    if finding.action:
        out.text(finding.action, prefix="    ")
    if finding.state not in ("outstanding", "skipped"):
        out.text(finding.state.capitalize() + ".", prefix="    ",
                 role="success" if finding.state in ("applied", "resolved") else "file")
    elif finding.edits and not approved and not skipped:
        out.text("Proposed fix available.", prefix="    ", role="file")


def run(repo, args, config, interactive, analyze):
    if args.missing_only:
        conflicts = [flag for flag in ("privacy", "portability", "public-ready", "history")
                     if getattr(args, flag.replace("-", "_"))]
        if conflicts:
            raise SmartError("--missing-only cannot be combined with " + ", ".join("--" + flag for flag in conflicts)
                             + ". Run those checks separately.")
    store = session.Store(repo, REVIEW_FILE, validator=saved_schema)
    if args.clear_session:
        removed = store.clear()
        message = "Saved repository review cleared." if removed else "No saved repository review for this worktree."
        print(json.dumps({"cleared": removed}) if args.json else message)
        return 0
    if args.fix and not interactive and not args.dry_run:
        raise SmartError("Applying review fixes requires an interactive terminal. Use git sr --dry-run to inspect.")
    resume = args.resume or args.session_status
    saved = store.read_checked() if resume or interactive else None
    draft = saved if resume else None
    recovery_pending = not resume and saved and saved.get("applying")
    if resume and draft is None:
        if args.session_status:
            print(json.dumps({"status": "empty"}) if args.json else "No saved repository review for this worktree.")
            return 0
        raise SmartError("No saved repository review for this worktree.")
    scope = settings(args)
    if draft:
        # Generation controls can change without invalidating saved proposals.
        if any((args.privacy, args.portability, args.docs, args.public_ready, args.committed, args.missing_only,
                args.exclude, args.history, args.writing_standard, args.writing_review is not None)):
            raise SmartError("Resume uses saved review scope. Start a new review to change scope.")
        scope = draft["scope"]
    identifiers = privacy_settings(args.user_config)
    exceptions = persistent(args.user_config, "review.privacy.exceptions")[0]
    identity = session.digest(decode(repo.git("rev-parse", "--path-format=absolute", "--git-common-dir")).strip())
    refs = repo.git("for-each-ref", "--format=%(refname) %(objectname)") if scope["history"] else b""
    profile_hash = session.digest([identifiers, scope, refs.hex()])
    revision = decode(repo.revision("HEAD")) if scope["committed"] else None
    if scope["committed"] and not revision:
        raise SmartError("There is no committed tree to review.")
    backend, provider_options, limit, exclusions = config
    if args.allow_sensitive:
        raise SmartError("Repository review always withholds sensitive content.")
    with args.activity.run("Scanning tracked repository files", detail="Local analysis"):
        findings, texts, evidence, coverage, dismissed = review.scan(
            repo, revision=revision, categories=scope["categories"], identifiers=identifiers,
            exceptions=exceptions, excludes=scope["excluded"], maximum=scope["maximum"],
            file_bytes=scope["file_bytes"], identity=identity, missing_only=scope.get("missing_only", False))
    fingerprint = observation(repo, texts, profile_hash)
    history_coverage = None
    approved = set()
    privacy_notice = "Semantic candidate classification skipped (AI disabled)." if backend == "disabled" else ""
    local_dismissed = len(dismissed)
    semantic_dismissed = 0
    note = "Deterministic checks only. Semantic review and AI-generated fixes skipped."
    if draft:
        if draft.get("profile_hash") != profile_hash:
            raise SmartError("The privacy profile or review scope changed. Start a fresh review.")
        findings, approved = restore(repo, draft, texts, fingerprint, scope["file_bytes"])
        for finding in findings:
            if finding.state == "accepted exception" and not (
                    finding.exception in exceptions or finding.global_exception in exceptions):
                finding.state = "outstanding"
            elif finding.state == "outstanding" and (
                    finding.exception in exceptions or finding.global_exception in exceptions):
                finding.state = "accepted exception"
                approved.discard(finding.id)
        history_coverage = draft.get("history")
        coverage["ai_files"] = draft.get("ai_files", 0)
        semantic_dismissed = draft.get("semantic_dismissals", 0)
        note = "Saved results. No new AI request was made."
    else:
        if scope["history"]:
            with args.activity.run("Scanning locally reachable history", detail="Local analysis"):
                historical, history_coverage = review.history(
                    repo, scope["categories"], identifiers, scope["history_limit"], scope["maximum"],
                    scope["file_bytes"], scope["excluded"], identity)
            findings.extend(historical)
        missing = [item.path for item in findings if item.title.startswith("Missing ")
                   and item.category == "docs" and item.path in NEW_DOCUMENTS]
        # Apply mandatory trusted sensitive filename exclusions to every AI input.
        from .safety import sensitive_filename
        safe_evidence = {path: text for path, text in evidence.items() if not sensitive_filename(path, exclusions)}
        coverage["withheld"] += len(evidence) - len(safe_evidence)
        evidence = safe_evidence
        unconfigured = backend in ("openai_compatible", "ollama") and not (
            provider_options.get("model") and provider_options.get("base_url"))
        if unconfigured:
            note = f"Backend unconfigured ({backend}). Set the endpoint and model to use AI review."
        elif backend != "disabled":
            try:
                custom = instructions(args.user_config, identifiers)
                context, catalog, candidates = build_context(evidence, missing, scope, limit, custom,
                                                              candidate_context(findings, texts))
                if (catalog or candidates) and (missing or not scope.get("missing_only")):
                    for attempt in (False, True):
                        try:
                            response = analyze("review", args, config, context, [], False,
                                               staged_paths=[], repair=attempt, repair_progress="1/1")
                            coverage["ai_files"] = len(context["files"])
                            fixes = proposed(response, catalog, identifiers, scope)
                            created = {edit.path for finding in fixes for edit in finding.edits if edit.before is None}
                            omitted = {path for path, old in catalog.values()
                                       if old is None and path in CORE_DOCUMENTS and path not in created}
                            if omitted and not attempt:
                                raise SmartError("AI review omitted a requested README.md or AGENTS.md proposal.")
                            ignored = classified_candidates(response, candidates)
                            semantic_dismissed = len(ignored)
                            dismissed.extend(["AI corroborated explicit example context"] * semantic_dismissed)
                            findings = [finding for finding in findings if finding.id not in ignored]
                            note = ("AI did not propose every requested document. Local drafts are shown where available."
                                    if omitted else "AI-assisted review used the supplied files only.")
                            findings = correlate(findings, fixes)
                            break
                        except SmartError as exc:
                            if attempt or exc.code not in ("invalid-field-value",
                                                           "missing-required-field", "unexpected-field", "repository-state"):
                                raise
                    # Requests rejected by a backend are not retried here unless
                    # the backend returned a structured validation failure.
                elif not scope.get("missing_only") or missing:
                    note = "No sanitized evidence fit the AI review budget."
                else:
                    note = "No missing documents need AI generation. Local support file proposals are available where applicable."
            except SmartError:
                note = f"AI review unavailable or rejected ({backend}). Local findings are available."
        for finding in findings:
            if (finding.category == "docs" and finding.title.startswith("Missing ") and finding.path in CORE_DOCUMENTS
                    and not finding.edits and evidence):
                stub = documentation_stub(repo, finding.path, evidence)
                if stub and not private(stub, identifiers):
                    finding.edits = [review.Edit(finding.path, None, stub)]
                    finding.action = "Create an evidence-based starter document."
    for finding in findings:
        if revision and finding.edits:
            finding.action = "Review current working-tree files to propose changes to this file."
            finding.edits.clear()
        elif any(private(edit.after, identifiers) or not review_changes.supports(edit.path)
                 for edit in finding.edits):
            finding.action = "The candidate fix targets a protected path or leaves sensitive content in the replacement."
            finding.edits.clear()
    privacy_counts = {"local_dismissals": local_dismissed, "semantic_dismissals": semantic_dismissed,
                      "retained": sum(finding.category in ("privacy", "portability") for finding in findings)}
    if args.verbose or args.debug:
        for reason, count in sorted(Counter(dismissed).items()):
            print(f"Privacy review omitted {count}: {reason}.", file=sys.stderr)
    if args.json:
        rows = [{"id": finding.id, **asdict(finding)} for finding in findings]
        for row in rows:
            row["path"] = "[withheld]" if private(row["path"], identifiers) else row["path"]
            for edit in row["edits"]:
                # The raw baseline may contain a private path.
                edit.pop("before")
                if private(edit["path"], identifiers):
                    edit["path"] = "[withheld]"
                if private(edit["after"], identifiers):
                    edit["after"] = "[withheld]"
        print(json.dumps({"scope": scope, "backend": backend, "note": note, "coverage": coverage,
                          "history": history_coverage, "findings": rows, "ai_usage": args.ai_usage,
                          "privacy_analysis": privacy_counts, "privacy_note": privacy_notice}))
        return 0

    tree = "Dirty" if repo.git("-c", "core.fsmonitor=false", "status", "--porcelain", "-z", local_objects=True) else "Clean"

    def header(out):
        out.heading("Repository review")
        out.text(f"Profile: {'Public release' if scope['profile'] == 'public-ready' else scope['profile'].capitalize()}")
        out.text(f"Backend: {BACKEND_LABELS[backend]}")
        out.text(f"Working tree: {tree}")
        out.text(f"Scope: {'committed HEAD' if revision else 'current tracked working-tree files'}")
        if backend == "disabled" and not draft:
            out.text("Deterministic checks only. Semantic candidate classification skipped (AI disabled).")
        out.blank()

    def summary(out, *, warnings_only=False):
        fixable = sum(bool(finding.edits) and finding.state == "outstanding" for finding in findings)
        outstanding = sum(finding.severity == "REVIEW_REQUIRED" and finding.state == "outstanding"
                          and finding.id not in approved for finding in findings)
        out.screen_summary = f"{fixable} fixes available · {outstanding} require review · {len(approved)} approved"
        out.heading("Review summary", blank=True)
        out.metrics((("Findings", len(findings)), ("Fixes available", fixable), ("Requires review", outstanding),
                     ("Approved", len(approved)), ("Skipped", sum(item.state == "skipped" for item in findings))))
        if warnings_only:
            return
        out.heading("Review coverage", blank=True)
        out.text(note)
        if privacy_notice:
            out.text(privacy_notice)
        if not identifiers:
            out.text("Privacy profile is empty. General privacy checks still run.")
            out.text("To fill in your basic profile, run:")
            out.text("git smart config privacy-profile", prefix="  ", role="file")
        out.text(f"Writing standard: {STANDARDS[scope['standard']]} · Formal compliance not evaluated.")
        out.text(f"Privacy and portability: {privacy_counts['retained']} retained · "
                 f"{privacy_counts['local_dismissals']} local dismissals · "
                 f"{privacy_counts['semantic_dismissals']} semantic dismissals")
        out.text(f"Tracked {coverage['tracked']} · Locally scanned {coverage['text']} · Sent to AI {coverage['ai_files']}")
        out.text("AI context prioritizes sanitized documentation, manifests, and source files that fit the request budget.")
        out.text("Withheld files were scanned locally and kept out of AI context. Excluded files were outside the local scan scope.")
        if not resume:
            out.text(f"Other locally scanned files not in AI results: "
                     f"{coverage['text'] - coverage['withheld'] - coverage['ai_files']} "
                     "(file type, budget, or AI unavailable or disabled).")
        omitted = ("large", "binary", "excluded", "special", "unavailable", "budget", "withheld")
        out.text(" · ".join(f"{key.capitalize()} {coverage[key]}" for key in omitted if coverage[key]))
        if history_coverage:
            out.text(f"History: {history_coverage['commits']} local commits · "
                     f"{history_coverage['path_blobs']} path/blob pairs"
                     + (" · shallow clone" if history_coverage["shallow"] else "")
                     + (" · budget reached" if history_coverage["limited"] else "")
                     + (f" · {history_coverage.get('unavailable', 0)} unavailable blobs"
                        if history_coverage.get("unavailable") else ""))
        else:
            out.text("History was not reviewed.")
        out.text("Findings reflect the scanned evidence. Review coverage does not certify publication readiness.", role="file")

    def persist(applying=()):
        nonlocal saved
        if recovery_pending:
            raise SmartError("An interrupted remediation checkpoint is still saved. Resume it before replacing it.")
        record = {"version": 1, "scope": scope, "fingerprint": fingerprint, "profile_hash": profile_hash,
                  "findings": saved_findings(findings, identifiers), "approved": sorted(approved),
                  "history": history_coverage, "ai_files": coverage["ai_files"], "applying": list(applying),
                  "semantic_dismissals": semantic_dismissed}
        store.save(record, saved)
        saved = record

    def title_diff(finding, screen):
        ui.review_diff(screen, repo, redacted_diff(review_changes.diff(finding.edits), identifiers), "Proposed remediation · " + finding.title)

    def choose_finding(screen, title, choices):
        def view(out):
            out.heading(title)
            for number, finding in choices:
                out.text(finding.title, prefix=f"  [{number}]  ")
            out.actions((("B", "Return to findings"),))
        answer = screen.ask(view, "Finding number [B]: ", "b", key=title)
        return answer if any(answer == str(number) for number, _ in choices) else ""

    if args.session_status:
        out = ui.Display()
        header(out)
        summary(out)
        print(f"Saved review validated · {len(approved)} approved")
        return 0
    if not interactive or args.dry_run:
        header(ui.Display())
        out = ui.Display()
        for number, finding in enumerate(findings, 1):
            out.group_gap(number - 1)
            render_finding(out, finding, number, finding.id in approved)
        summary(out)
        return 0
    notice = ("Saving or applying this review replaces the previous saved review."
              if saved and not resume else "")
    warning_review = False
    with Screens(args.navigation_style, diff=args.diff_preferences) as screen:
        while True:
            indexed = list(enumerate(findings, 1))
            fixable = [(number, finding) for number, finding in indexed
                       if finding.edits and finding.state == "outstanding"]
            exceptions_available = [(number, finding) for number, finding in indexed
                                    if finding.exception and finding.state in ("outstanding", "accepted exception")]
            def overview(out):
                if warning_review:
                    out.heading("Warning review")
                else:
                    header(out)
                rows = [(number, finding) for number, finding in indexed
                        if not warning_review or finding.severity != "INFO"]
                for offset, (number, finding) in enumerate(rows):
                    out.group_gap(offset)
                    render_finding(out, finding, number, finding.id in approved)
                summary(out, warnings_only=warning_review)
                if notice:
                    out.text(notice)
                if warning_review:
                    out.actions((("B", "Return to findings"),))
                    return
                actions = [("V", "Save and exit"), ("Q", "Cancel")]
                if findings:
                    actions.insert(0, ("I", "Inspect finding"))
                if fixable:
                    actions[1:1] = [("D", "Inspect proposed diff"), ("S", "Select fixes to approve")]
                if any(finding.severity != "INFO" for finding in findings):
                    actions.insert(-2, ("W", "Review warnings"))
                if exceptions_available:
                    actions.insert(-2, ("P", "Manage privacy exceptions"))
                actions.insert(-2, ("R", "Reanalyze repository"))
                if approved:
                    actions.insert(0, ("A", f"Review and apply approved fixes ({len(approved)})"))
                elif fixable:
                    actions.insert(0, ("A", f"Review fixes for application ({len(fixable)})"))
                out.actions(actions)
                out.text("Enter a finding number to inspect it.")

            answer = screen.ask(overview, "Finding number [B]: " if warning_review else "Selection [Q]: ",
                                "b" if warning_review else "q",
                                key="review-warnings" if warning_review else "repository-review").lower()
            notice = ""
            if warning_review and answer in ("b", "q"):
                warning_review = False
                continue
            if warning_review and not any(answer == str(number) and finding.severity != "INFO"
                                          for number, finding in indexed):
                notice = "Enter a displayed finding number or B."
                continue
            if answer == "w" and any(finding.severity != "INFO" for finding in findings):
                warning_review = True
                continue
            if answer == "r":
                def reanalyze(out):
                    out.heading("Reanalyze repository")
                    out.text("A fresh review discards unsaved decisions and may make a new AI request.")
                    if resume:
                        out.text("A fresh review uses the current scope settings instead of the saved scope.")
                if screen.ask(reanalyze, "Reanalyze? [y/N]: ", "n").lower() == "y":
                    with screen.suspended():
                        launcher = Path(__file__).resolve().parents[2] / "bin/git-smart-review"
                        os.execv(launcher, [str(launcher), *(arg for arg in sys.argv[1:] if arg != "--resume")])
                continue
            if answer == "q":
                return 130
            if answer == "v":
                try:
                    persist()
                    break
                except (SmartError, OSError) as exc:
                    notice = str(exc) if isinstance(exc, SmartError) else "Could not write the private review file."
                    continue
            if answer == "a" and approved:
                selected = [finding for finding in findings if finding.id in approved and finding.state == "outstanding"]
                edits = [edit for finding in selected for edit in finding.edits]
                if len({edit.path for edit in edits}) != len(edits):
                    notice = "Approved fixes overlap on a file. Skip one fix or apply them separately."
                    continue
                def confirm(out):
                    out.heading("Apply approved fixes")
                    for finding in selected:
                        out.text(finding.title, prefix="  ")
                    out.actions((("D", "Inspect combined diff"), ("Y", "Apply to working tree"), ("B", "Return")))
                while True:
                    consent = screen.ask(confirm, "Selection [B]: ", "b", key="apply-review").lower()
                    if consent == "d":
                        ui.review_diff(screen, repo, redacted_diff(review_changes.diff(edits), identifiers),
                                       "Combined proposed remediation")
                    else:
                        break
                if consent != "y":
                    continue
                with screen.suspended(), store.locked():
                    if observation(repo, texts, profile_hash) != fingerprint:
                        raise SmartError("HEAD or the index changed after review. Start a fresh review.")
                    persist(finding.id for finding in selected)
                    with args.activity.run("Validating and applying approved fixes", detail="Local validation"):
                        review_changes.apply(repo, edits, scope["file_bytes"])
                    for finding in selected:
                        finding.state = "resolved" if (
                            finding.title.startswith("Missing ") or finding.title == "No root ignore file"
                            or (finding.title == "Personal home path" and all(not review.HOME.search(edit.after)
                                                                              for edit in finding.edits))
                        ) else "applied"
                        approved.discard(finding.id)
                        finding.edits.clear()
                    # Rescan tracked content for the saved checkpoint. Created
                    # files remain untracked and native Git retains the index.
                    refreshed = {}
                    for path in texts:
                        try:
                            value, _ = review.working_file(repo.root, path, scope["file_bytes"])
                            if value is not None:
                                refreshed[path] = value
                        except OSError:
                            continue
                    texts = refreshed
                    fingerprint = observation(repo, texts, profile_hash)
                    persist()
                    print(f"Applied and verified {ui.count_label(len(edits), 'worktree edit')}. Review semantic outcomes locally.")
                def finish(out):
                    out.heading("Repository fixes applied")
                    out.text("The index was preserved. Verified file content matches the approved fixes.")
                    out.actions((("C", "Open Git Smart commit planning"), ("B", "Return to findings")))
                if screen.ask(finish, "Selection [B]: ", "b", key="review-finish").lower() == "c":
                    with screen.suspended():
                        print("Opening Git Smart commit planning.", flush=True)
                        launcher = Path(__file__).resolve().parents[2] / "bin/git-smart-batch"
                        os.execv(launcher, [str(launcher), "--interactive", "--no-push"])
                continue
            shortcut = answer
            if answer == "i" and findings:
                answer = choose_finding(screen, "Inspect finding", indexed)
            elif answer in ("a", "d", "s") and fixable:
                answer = choose_finding(screen, "Inspect proposed diff" if answer == "d" else "Select fixes to approve",
                                        fixable)
            elif answer == "p" and exceptions_available:
                answer = choose_finding(screen, "Manage privacy exceptions", exceptions_available)
            if not answer:
                continue
            if not answer.isdecimal() or len(answer) > 6 or not 1 <= int(answer) <= len(findings):
                notice = "Choose a finding number or an available action."
                continue
            index = int(answer) - 1
            finding = findings[index]
            if shortcut == "d":
                title_diff(finding, screen)
            while True:
                def details(out):
                    out.heading("Finding details")
                    render_finding(out, finding, index + 1, finding.id in approved)
                    if not finding.commit and finding.state == "outstanding":
                        show_evidence(out, finding, texts.get(finding.path), identifiers)
                    if not finding.edits and finding.state == "outstanding":
                        out.text("No proposed fix. " + manual_reason(finding), role="file")
                    actions = [("B", "Return to warning review" if warning_review else "Return to findings")]
                    if finding.edits and finding.state == "outstanding":
                        actions[:0] = [("D", "Inspect proposed diff"),
                                       ("A", "Revoke fix approval" if finding.id in approved else "Approve fix"),
                                       ("E", "Edit proposed fix"), ("S", "Skip finding")]
                    elif finding.state == "outstanding":
                        actions.insert(0, ("S", "Skip finding"))
                    elif finding.state == "skipped":
                        actions.insert(0, ("S", "Restore finding"))
                    if finding.exception and finding.state == "outstanding":
                        actions.insert(-1, ("X", "Create repository privacy exception"))
                        actions.insert(-1, ("G", "Create global exact-occurrence exception"))
                    elif finding.state == "accepted exception":
                        actions.insert(-1, ("X", "Remove saved exceptions for this occurrence"))
                    out.actions(actions)
                action = screen.ask(details, "Selection [B]: ", "b", key=("finding", index)).lower()
                if action in ("b", "q"):
                    break
                if action == "d" and finding.edits:
                    title_diff(finding, screen)
                if action == "a" and finding.edits and finding.state == "outstanding":
                    if finding.id in approved:
                        approved.discard(finding.id)
                    else:
                        approved.add(finding.id)
                if action == "e" and finding.edits and finding.state == "outstanding":
                    updated = []
                    for edit in finding.edits:
                        replacement = ui.edit(repo, edit.after, screens=screen)
                        if (not replacement.strip() or replacement == edit.before or private(replacement, identifiers)
                                or len(replacement.encode()) > scope["file_bytes"]):
                            raise SmartError("Edited replacement is empty, sensitive, oversized, or identical to the original.")
                        if edit.path.endswith(".toml"):
                            import tomllib
                            try:
                                tomllib.loads(replacement)
                            except ValueError as exc:
                                raise SmartError("The edited replacement is not valid TOML.") from exc
                        updated.append(review.Edit(edit.path, edit.before, replacement))
                    approved.discard(finding.id)
                    finding.edits = updated
                if action == "s":
                    approved.discard(finding.id)
                    finding.state = "outstanding" if finding.state == "skipped" else "skipped"
                if action == "x" and finding.state == "accepted exception":
                    def remove_view(out):
                        out.heading("Remove saved privacy exceptions for this occurrence?")
                        out.text("This removes both repository and global exceptions for this exact reference.")
                    if screen.ask(remove_view, "Remove exceptions? [y/N]: ", "n").lower() == "y":
                        change_exception(finding, remove=True)
                elif action in ("x", "g") and finding.exception and finding.state == "outstanding":
                    def exception_view(out):
                        out.heading("Save a global exception for this exact occurrence?" if action == "g"
                                    else "Save an exception for this exact repository occurrence?")
                        out.text("Credential findings and transmission safeguards remain active.")
                    if screen.ask(exception_view, "Save exception? [y/N]: ", "n").lower() == "y":
                        change_exception(finding, global_scope=action == "g")
                        approved.discard(finding.id)
    print("Repository review saved in worktree metadata.")
    return 0
