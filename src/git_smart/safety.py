"""Preflight checks for model input."""

import fnmatch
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


def check_context(payload, paths, limit, exclusions, allow_sensitive):
    if limit < 1 or len(payload.encode("utf-8")) > limit:
        raise SmartError("Complete analysis exceeds the context limit. Narrow the work with native Git or increase the limit.")
    blocked_path = any(
        fnmatch.fnmatchcase(value, pattern)
        for path in paths for value in (path, path.rsplit("/", 1)[-1])
        for pattern in (*SENSITIVE_PATHS, *exclusions)
    )
    if not allow_sensitive and (blocked_path or SECRET.search(payload)):
        raise SmartError("Potentially sensitive input withheld. Review locally before using --allow-sensitive.")
