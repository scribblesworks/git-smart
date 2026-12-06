"""Request and repair a batch plan before any Git changes are permitted."""

import json
import sys

from .batch import PlanIssue, prepare
from .git import SmartError
from .models import SchemaError
from .settings_registry import BACKENDS

SCHEMA_VERSION = 1


class PlanFailure(SmartError):
    def __init__(self, issues, attempts):
        self.issues = issues
        self.attempts = attempts
        heading = (f"Unable to produce a valid commit plan after {attempts} repair attempt(s)."
                   if attempts else "Batch plan validation failed.")
        lines = [heading, "", *(f"  {issue.text()}" for issue in issues[:8])]
        if len(issues) > 8:
            lines.append(f"  {len(issues) - 8} more issue(s). Use --diagnostics for all codes.")
        lines.extend(("", "No changes have been staged or committed by Git Smart."))
        super().__init__("\n".join(lines), code="invalid-plan", category="backend_errors")


def trace(args, event, **fields):
    if args.diagnostics:
        print(json.dumps({"event": event, "schema_version": SCHEMA_VERSION, **fields}),
              file=sys.stderr, flush=True)
    elif args.verbose or args.debug:
        if event == "validation":
            details = [issue["code"] for issue in (*fields["issues"], *fields["normalized"])]
            if details:
                print("Plan validation codes: " + ", ".join(dict.fromkeys(details)),
                      file=sys.stderr, flush=True)
        elif event in ("invalid-structure", "request-failed"):
            print("Plan request code: " + fields["code"], file=sys.stderr, flush=True)


def constrained_schema(schema, unit_ids):
    # Keep the strict provider schema small. The local validator checks all
    # references, including when the provider does not enforce this enum.
    if 0 < len(unit_ids) <= 256:
        props = schema["properties"]["groups"]["items"]["properties"]
        for entries in (props["units"], props["warnings"]["items"]["properties"]["units"]):
            entries["items"]["enum"] = unit_ids
    return schema


def requested_plan(args, config, context, paths, staged_paths, analyze, catalog, attempts):
    valid = [unit for unit in catalog.visible if unit not in catalog.conflicts]
    trace(args, "planning", backend=config[0] if config[0] in BACKENDS else "unknown",
          supplied_units=list(catalog.visible), valid_units=valid)
    protected = {}
    count = 0
    has_staged = bool(context["staged_diff"])
    while True:
        try:
            response = analyze("batch", args, config, context, paths, False,
                               staged_paths=staged_paths, repair=bool(count),
                               repair_progress=f"{count}/{attempts}")
        except SchemaError as exc:
            trace(args, "invalid-structure", attempt=count, code=exc.code, field=exc.field)
            raise PlanFailure([PlanIssue(exc.code, str(exc))], count) from exc
        except SmartError as exc:
            trace(args, "request-failed", attempt=count, code=exc.code)
            if not count:
                raise
            labels = {
                "context_limitations": "The correction request exceeds the context limit.",
                "sensitive_content": "Sensitive content prevented sending the correction request.",
            }
            issue = PlanIssue("repair-request-failed",
                              labels.get(exc.category, "The backend did not complete the correction request."))
            raise PlanFailure([*validation.issues, issue], count) from exc

        with args.activity.run("Validating plan"):
            validation = prepare(response, catalog, has_staged, args.warning_policy)
        items = response["groups"]
        if protected:
            actual = {item["id"]: item for item in items}
            if any(actual.get(key) != group for key, group in protected.items()):
                validation.issues.append(PlanIssue(
                    "repair-changed-valid-group", "Correction changed or removed a protected group.",
                ))
        trace(args, "validation", attempt=count, group_count=len(items),
              issues=[item.as_dict() for item in validation.issues],
              normalized=[item.as_dict() for item in validation.normalized])
        if not validation.issues:
            if (count or validation.normalized) and not args.json and not args.presentation.silent:
                suffix = " Identical references within a group were collapsed." if validation.normalized else ""
                print("Plan validation passed." + suffix, file=sys.stderr, flush=True)
            return validation, count, response
        if count == attempts:
            raise PlanFailure(validation.issues, count)
        if not count:
            affected = {number for issue in validation.issues for number in issue.groups}
            protected = {item["id"]: item for number, item in enumerate(items, 1)
                         if number not in affected}

        count += 1
        if not args.json and not args.presentation.silent:
            print(f"Generated plan failed validation: {validation.issues[0].text()}",
                  file=sys.stderr, flush=True)
            print(f"Requesting a targeted correction (attempt {count} of {attempts})…",
                  file=sys.stderr, flush=True)
        context = {
            "staged_diff": "",
            "has_existing_index_changes": has_staged,
            "rejected_plan": response,
            "validation_failures": [item.as_dict() for item in validation.issues],
            "valid_units": valid,
            "protected_groups": list(protected),
        }
        paths, staged_paths = [], []
