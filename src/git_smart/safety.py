"""Preflight checks for model input."""

import fnmatch
import json
import re

from .git import SmartError

SENSITIVE_PATHS = (
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.tfstate*", "id_rsa*",
    "id_ed25519*", ".netrc", ".npmrc", "credentials", ".aws/*", "*/.aws/*",
)
SECRET = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"
    r"|\b(?:gh[pousr]_|github_pat_|sk-|xox[baprs]-)[A-Za-z0-9_-]{12,}"
    r"|\b(?:password|secret|api[_-]?key|token)\s*[:=]\s*[\"']?[^\s\"']{6,}",
    re.IGNORECASE,
)


def contains_secret(value):
    if isinstance(value, str):
        return bool(SECRET.search(value))
    if isinstance(value, dict):
        return any(contains_secret(item) for item in value.values())
    if isinstance(value, list):
        return any(contains_secret(item) for item in value)
    return False


def sensitive_filename(path, exclusions):
    return any(
        fnmatch.fnmatchcase(value, pattern)
        for value in (path, path.rsplit("/", 1)[-1])
        for pattern in (*SENSITIVE_PATHS, *exclusions)
    )


def sensitive_path(path, exclusions):
    return contains_secret(path) or sensitive_filename(path, exclusions)


def safe_path(path):
    return SECRET.sub("[REDACTED]", path)


def check_context(payload, paths, staged_paths, limit, exclusions, allow_sensitive):
    if limit < 1 or len(payload.encode("utf-8")) > limit:
        raise SmartError(
            "Complete analysis exceeds the context limit. Narrow the work with native Git or increase the limit.",
            code="context-limit", category="context_limitations",
        )
    if allow_sensitive:
        return

    data = json.loads(payload)
    context = data["untrusted_repository_data"]
    flagged = {path for path in paths if sensitive_path(path, exclusions)}
    flagged.update(unit["path"] for unit in context.get("units", ()) if contains_secret(unit))

    # Git emits these file sections and the NUL-delimited name list in the
    # same order. Read names from the list so Git's patch quoting is irrelevant.
    staged_diff = context["staged_diff"]
    sections = re.split(r"(?m)(?=^diff --git )", staged_diff)[1:]
    sources = []
    if contains_secret(staged_diff):
        if len(sections) == len(staged_paths) and sections:
            flagged.update(path for path, section in zip(staged_paths, sections)
                           if contains_secret(section))
        else:
            sources.append("Staged diff (file could not be identified)")
    for value, label in (
        (context.get("recent_subjects"), "Recent commit subjects"),
        (context.get("starting_paths"), "Starting paths"),
        (data["user_guidance"], "Regeneration guidance"),
    ):
        if contains_secret(value):
            sources.append(label)

    if flagged or sources or contains_secret(data):
        details = [f"  {ascii(safe_path(path))}" for path in sorted(flagged)]
        details.extend(f"  {source}" for source in sources)
        raise SmartError("\n".join([
            "Potentially sensitive input withheld. Review locally before using --allow-sensitive.",
            *details,
        ]), code="sensitive-input", category="sensitive_content")
