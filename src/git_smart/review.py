"""Local evidence and deterministic repository review."""

import fnmatch
import ipaddress
import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from .git import SmartError, decode
from .safety import SECRET, sensitive_filename
from .session import checksum, digest

HOME = re.compile(r"(?<![\w/])(?:/home/|/Users/|[A-Za-z]:[\\/]Users[\\/])[A-Za-z0-9_.-]+(?:[/\\][\w./\\-]*)?")
EMAIL = re.compile(r"\b[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}\b")
ADDRESS = re.compile(r"(?<![\w.])(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?![\w.])")
INTERNAL = re.compile(r"\b[\w-]+(?:\.[\w-]+)*\.(?:internal|local|lan|corp|home\.arpa)\b", re.I)
ATTRIBUTION = re.compile(r"copyright|contributors?|authors?|spdx", re.I)
NETWORKS = tuple(ipaddress.ip_network(entry) for entry in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
PRIVATE_URL = re.compile(r"(?:ssh://|git@)[^\s<>]+")
CREDENTIAL_ASSIGNMENT = re.compile(
    r"\b(?:[a-z0-9]+[_-])*(?:password|secret|api[_-]?key|token)[\"']?\s*[:=]\s*"
    r"[\"']?([^\s\"',;}]{6,})", re.I)
STRONG_CREDENTIAL = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"
    r"|\b(?:gh[pousr]_|github_pat_|sk-|xox[baprs]-)[A-Za-z0-9_-]{12,}", re.I)
PLACEHOLDER = re.compile(
    r"(?:(?:example|dummy|fake|mock|test|synthetic|fixture)[_-])+"
    r"(?:api[_-]key|key|password|token|secret|credential|(?:private[_-])?value)(?:[_-][0-9]+)?"
    r"|(?:mock|fixture)(?:credential|secret|token)[0-9]+"
    r"|changeme|replace[_-]me|your[_-](?:api[_-]key|token|password)",
    re.I)
SHELL_HOME = re.compile(r'(\s*(?:cd |[A-Za-z_][A-Za-z0-9_]*=))"(/(?:home|Users)/[\w.-]+)(/[\w./-]*)?"(\s*)')
SKIP = {".venv", "venv", "node_modules", "__pycache__", "dist", "build", "vendor", ".terraform", ".cache"}
RUNTIME = {".DS_Store", "Thumbs.db", ".coverage"}
EVIDENCE_NAMES = {"readme", "agents.md", "claude.md", "makefile", "dockerfile", "pyproject.toml",
                  "package.json", "cargo.toml", "go.mod", "requirements.txt", "install.sh", ".gitignore"}
EVIDENCE_SUFFIXES = {".md", ".rst", ".toml", ".json", ".yaml", ".yml", ".tf", ".sh", ".py", ".js",
                     ".ts", ".rs", ".go", ".rb", ".java", ".cs", ".c", ".cpp"}

CATEGORIES = {
    "general": {"privacy", "portability", "docs", "hygiene"},
    "public-ready": {"privacy", "portability", "docs", "hygiene", "publication"},
}


@dataclass
class Edit:
    path: str
    before: str | None
    after: str


@dataclass
class Finding:
    category: str
    severity: str
    title: str
    explanation: str
    path: str = ""
    line: int = 0
    source: str = "Local scan"
    action: str = ""
    edits: list[Edit] = field(default_factory=list)
    commit: str = ""
    exception: str = ""
    state: str = "outstanding"
    global_exception: str = ""

    @property
    def id(self):
        return digest([self.category, self.title, self.path, self.line, self.commit, self.source,
                       [(edit.path, edit.before, edit.after) for edit in self.edits]])[:20]


def safe_parts(path):
    parts = path.split("/")
    if not path or any(part in ("", ".", "..") or part.casefold() == ".git" for part in parts):
        raise ValueError("Unsafe repository path")
    return parts


def parent_fd(root, path):
    *parents, filename = safe_parts(path)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(root, flags)
    try:
        for part in parents:
            next_fd = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        return fd, filename
    except BaseException:
        os.close(fd)
        raise


def text_from(raw):
    if b"\0" in raw:
        return None
    try:
        text = raw.decode("utf-8")
    except UnicodeError:
        return None
    if any(not char.isprintable() and char not in "\n\t\r" for char in text):
        return None
    return text


def working_file(root, path, limit):
    fd, name = parent_fd(root, path)
    try:
        with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                return None, "special"
            if info.st_size > limit:
                return None, "large"
            raw = stream.read(limit + 1)
            if len(raw) > limit:
                return None, "large"
    finally:
        os.close(fd)
    text = text_from(raw)
    return text, "binary" if text is None else "text"


def inventory(repo, commit=None):
    if commit is not None:
        entries = repo.git("ls-tree", "-r", "-z", "--full-tree", commit, local_objects=True)
    else:
        entries = repo.git("ls-files", "--stage", "-z")
    paths = {}
    for entry in entries.split(b"\0"):
        if entry:
            metadata, path = entry.split(b"\t", 1)
            mode, middle, last = metadata.split()
            paths[os.fsdecode(path)] = (mode, decode(last if commit is not None else middle))
    return paths


def blob(repo, oid, limit):
    if int(repo.git("cat-file", "-s", oid, local_objects=True)) > limit:
        return None, "large"
    value = text_from(repo.git("cat-file", "blob", oid, local_objects=True))
    return value, "text" if value is not None else "binary"


def literals(line, identifiers):
    return any(re.search(r"(?<![\w.-])" + re.escape(value) + r"(?![\w.-])", line, re.I)
               if value[0].isalnum() and value[-1].isalnum() else value.casefold() in line.casefold()
               for value in identifiers)


def signals(line, identifiers):
    if SECRET.search(line) or CREDENTIAL_ASSIGNMENT.search(line):
        yield "credential", "Potential credential", "A local credential pattern matched. The value was withheld."
    if literals(line, identifiers):
        if ATTRIBUTION.search(line):
            yield "attribution", "", ""
        else:
            yield "identifier", "Configured personal identifier", "A value from the local privacy profile matched."
    if HOME.search(line):
        yield "home-path", "Personal home path", "An absolute home directory may depend on the original machine."
    if INTERNAL.search(line) or PRIVATE_URL.search(line) or any(
        any(ipaddress.ip_address(match.group()) in network for network in NETWORKS)
        for match in ADDRESS.finditer(line) if all(int(part) <= 255 for part in match.group().split("."))
    ):
        yield "endpoint", "Possible private endpoint", "Verify whether this infrastructure reference is intentional."
    if EMAIL.search(line):
        if ATTRIBUTION.search(line):
            yield "attribution", "", ""
        else:
            yield "email", "Possible personal contact", "Verify whether this contact address belongs in project content."


def illustrative(check, value, path):
    """Classify recognizable examples for display only. Transmission stays conservative."""
    if check == "credential":
        # Recognize a literal detector fragment only when it has the regex
        # quantifier and alternation. Real key material takes precedence.
        strong = STRONG_CREDENTIAL.sub("", value)
        regex_marker = bool(re.fullmatch(r"""\s*r(['"])-----BEGIN \[A-Z \]\*PRIVATE KEY-----\|.*\1\s*,?\s*""",
                                         value))
        if STRONG_CREDENTIAL.search(value) and (not regex_marker or
                len(list(STRONG_CREDENTIAL.finditer(value))) != 1):
            return False
        if re.fullmatch(r"\s*\w+\s*=\s*re\.compile\(\s*", value):
            return True
        assignments = list(CREDENTIAL_ASSIGNMENT.finditer(strong))
        location = PurePosixPath(path)
        example_context = (
            bool(set(location.parts) & {"tests", "test", "fixtures", "examples", "mocks"})
            or location.name.startswith("test_")
            or location.suffix.casefold() in (".md", ".rst", ".example", ".sample")
            or bool(re.search(r"\b(?:fake|mock|test|example)[_-]\w*\s*[:=]", value, re.I))
        )
        return (regex_marker or (bool(assignments) and example_context)) and all(
            PLACEHOLDER.fullmatch(re.sub(r"(?:\\x1b\[[0-9;]*m|\\[nr])+$", "", item[1], flags=re.I))
            for item in assignments)
    if check == "endpoint":
        _, _, expression = value.partition("=")
        if expression.strip() == f're.compile(r"{PRIVATE_URL.pattern}")':
            return True
        domains = list(INTERNAL.finditer(value))
        addresses = [match for match in ADDRESS.finditer(value)
                     if all(int(part) <= 255 for part in match[0].split("."))
                     and any(ipaddress.ip_address(match[0]) in network for network in NETWORKS)]
        return (not PRIVATE_URL.search(value) and
                all(value[match.end():].startswith(".md") or
                    (match[0].rsplit(".", 1)[-1].isupper() and not any(quote in value for quote in ('"', "'")))
                    for match in domains) and
                all(any(value[match.start():].startswith(str(network)) for network in NETWORKS)
                    for match in addresses))
    if check == "email":
        return all(re.search(r"(?i)@(?:[\w-]+\.)*(?:example\.(?:com|net|org)|[\w-]+\.(?:example|test|invalid))$",
                             item[0]) for item in EMAIL.finditer(value))
    expressions = {"home-path": HOME}
    if check in expressions:
        return all(re.search(r"(?i)(?:^|[/@])(?:example(?:[-.]|$)|fixture[-.])", item[0])
                   for item in expressions[check].finditer(value))
    return False


def shell_fix(path, text, line):
    if not path.endswith(".sh"):
        return []
    lines = text.splitlines(keepends=True)
    selected = SHELL_HOME.fullmatch(lines[line - 1])
    if not selected:
        return []
    for index, value in enumerate(lines):
        match = SHELL_HOME.fullmatch(value)
        if match and match[2] == selected[2]:
            before, _, tail, after = match.groups()
            lines[index] = before + '"${HOME}' + (tail or "") + '"' + after
    return [Edit(path, text, "".join(lines))]


def compose_fix(path, text, number, identifiers):
    if PurePosixPath(path).name not in ("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml"):
        return []
    lines = text.splitlines(keepends=True)
    match = re.fullmatch(r"( +)([A-Z][A-Z0-9_]*(?:_HOST|_URL|_ENDPOINT)): ([^\r\n#]+)(\r?\n)?", lines[number - 1])
    if not match or not any(check in ("identifier", "endpoint") for check, *_ in signals(match[3], identifiers)):
        return []
    if any(check == "credential" for check, *_ in signals(match[3], identifiers)):
        return []
    name = match[2]
    lines[number - 1] = f'{match[1]}{name}: "${{{name}:?Set {name} before running Compose}}"' + (match[4] or "")
    return [Edit(path, text, "".join(lines))]


def inspect_text(path, text, categories, identifiers, exceptions, identity, revision=""):
    known = set()
    findings = []
    private = False
    proposed = set()
    dismissed = []
    for line, value in enumerate(text.splitlines(), 1):
        matches = list(signals(value, identifiers))
        checks = {match[0] for match in matches}
        for check, title, explanation in matches:
            private = True
            if check == "attribution":
                continue
            strong = check == "credential" and STRONG_CREDENTIAL.search(value)
            kind = "strong-credential" if strong else check
            category = "privacy" if check in ("credential", "identifier", "email") else "portability"
            if (category not in categories and not (revision or (check in ("home-path", "endpoint") and "privacy" in categories))
                    or kind in known or (check == "endpoint" and "identifier" in checks and "privacy" in categories)
                    or (check == "email" and "identifier" in checks and "privacy" in categories)):
                continue
            example = illustrative(check, value, path)
            if example and "identifier" not in checks:
                dismissed.append({"credential": "Recognized placeholder or credential detection regex",
                                  "endpoint": "Recognized detector syntax or network definition",
                                  "home-path": "Recognized example home path",
                                  "email": "Recognized example email address"}[check])
                continue
            key = digest([identity, path, check, line, value]) if check != "credential" else ""
            global_key = digest(["global", path, check, line, value]) if key else ""
            if key and (key in exceptions or global_key in exceptions) and not revision:
                continue
            known.add(kind)
            if strong:
                explanation = "The value matches a high-confidence key or token format. It was withheld from AI."
            action = {
                "credential": "Verify locally. Revoke or rotate confirmed credentials before history cleanup.",
                "identifier": "Decide whether this identifier should stay or which configuration should replace it.",
                "email": "Confirm whether the owner intended to publish this contact address.",
                "endpoint": "Check who needs this endpoint and how deployments should configure it.",
                "home-path": "Choose a portable location that preserves how the project uses this path.",
            }[check]
            edits = []
            if not revision and line not in proposed:
                if check == "home-path":
                    edits = shell_fix(path, text, line)
                elif check in ("identifier", "endpoint"):
                    edits = compose_fix(path, text, line, identifiers)
                if edits:
                    proposed.add(line)
                    action = ("Set the named environment variable before running Compose."
                              if check != "home-path" else "Use the current user's HOME directory.")
            findings.append(Finding(category, "REVIEW_REQUIRED" if check in ("credential", "identifier") else "ADVISORY",
                                    title, explanation, path, line, "Local " + ("history scan" if revision else "scan"),
                                    action, edits, revision, key if not revision else "",
                                    global_exception=global_key if not revision else ""))
    return findings, private, dismissed


def evidence_candidate(path):
    local = PurePosixPath(path)
    return (local.name.casefold().split(".", 1)[0] == "readme" or local.name.casefold() in EVIDENCE_NAMES
            or local.suffix.casefold() in EVIDENCE_SUFFIXES)


def scan(repo, *, revision, categories, identifiers, exceptions, excludes, maximum, file_bytes, identity,
         missing_only=False):
    paths = inventory(repo, revision)
    findings, texts, evidence = [], {}, {}
    coverage = {"tracked": len(paths), "text": 0, "large": 0, "binary": 0, "excluded": 0,
                "special": 0, "unavailable": 0, "budget": 0, "withheld": 0, "ai_files": 0}
    dismissed = []
    # Give root documentation and manifests priority within the local budget.
    ordered = sorted(paths, key=lambda name: ("/" in name, not evidence_candidate(name), name))
    for path in ordered:
        mode, oid = paths[path]
        name = PurePosixPath(path).name
        sensitive = sensitive_filename(path, ())
        if sensitive and "privacy" in categories:
            findings.append(Finding("privacy", "REVIEW_REQUIRED", "Sensitive filename",
                                    "The name matches a sensitive-file rule. Verify that this file belongs in Git.",
                                    path, action="Inspect the file locally and rotate any exposed credentials."))
        if mode in (b"120000", b"160000"):
            coverage["special"] += 1
            continue
        generated = bool(set(path.split("/")) & SKIP or name in RUNTIME or name.endswith((".pyc", ".log")))
        if generated and "hygiene" in categories:
            findings.append(Finding("hygiene", "ADVISORY", "Tracked runtime or generated file",
                                    "Verify whether this generated or runtime file belongs in Git.", path,
                                    action="Decide whether to untrack the file and add an ignore rule."))
        if any(fnmatch.fnmatchcase(path, pattern) for pattern in excludes) or (generated and not sensitive):
            coverage["excluded"] += 1
            continue
        if sum(coverage[key] for key in ("text", "binary", "large", "unavailable")) >= maximum:
            coverage["budget"] += 1
            continue
        try:
            text, kind = blob(repo, oid, file_bytes) if revision else working_file(repo.root, path, file_bytes)
        except (OSError, ValueError, SmartError):
            coverage["unavailable"] += 1
            continue
        coverage[kind] += 1
        if text is None:
            continue
        detected, private, examples = inspect_text(path, text, categories, identifiers, exceptions, identity)
        dismissed.extend(examples)
        findings.extend(detected)
        texts[path] = text
        if private or sensitive or not path.isprintable() or any(signals(path, identifiers)) or generated:
            coverage["withheld"] += 1
        elif evidence_candidate(path):
            evidence[path] = text
    names = {name.casefold() for name in paths if "/" not in name}
    if not revision:
        names.update(path.name.casefold() for path in repo.root.iterdir())

    def absent(path):
        return (path.casefold() not in names
                and not any(fnmatch.fnmatchcase(path, pattern) for pattern in excludes)
                and (revision or not os.path.lexists(repo.root / path)))

    for document, present, severity in (
        ("README.md", any(re.fullmatch(r"readme(?:\.[\w-]+)?", name) for name in names), "REVIEW_REQUIRED"),
        ("AGENTS.md", "agents.md" in names, "ADVISORY"),
    ):
        if "docs" in categories and not present and absent(document):
            findings.append(Finding("docs", severity, f"Missing {document}",
                                    "No matching project-level document is tracked.",
                                    document, action="Create the document from observed project behavior."))
    if missing_only:
        existing = names | {
            path.name.casefold() for path in map(PurePosixPath, paths)
            if path.parent.as_posix().casefold() in (".github", "docs")
        }
        for path, relevant in (
            ("CONTRIBUTING.md", bool({"package.json", "pyproject.toml", "Cargo.toml", "go.mod", "Makefile"} & evidence.keys())),
            ("SECURITY.md", "docs/security-policy.md" in evidence),
            ("CHANGELOG.md", any(name.startswith(("changes/", "docs/releases/")) for name in evidence)),
        ):
            stem = path.casefold().split(".")[0]
            has_equivalent = any(stem + extension in existing for extension in ("", ".md", ".markdown", ".rst", ".txt"))
            if relevant and not has_equivalent and absent(path):
                findings.append(Finding("docs", "ADVISORY", f"Missing {path}",
                                        "Tracked evidence can support a project-level document.",
                                        path, action="Create the document from the supplied evidence."))
    if "publication" in categories or missing_only:
        templates = {".env.example", ".env.sample", ".env.template", "example.env"}
        if not revision and ".env" in texts and not names & templates and absent(".env.example"):
            variables = sorted(set(re.findall(r"(?m)^(?:export )?([A-Z][A-Z0-9_]*)=", texts[".env"])))
            if variables:
                example = "# Set these values in your local environment.\n"
                example += "".join(f"{variable}=\n" for variable in variables)
                findings.append(Finding("hygiene" if missing_only else "publication", "ADVISORY", "Missing environment example",
                                        "The tracked environment file defines variables without a shareable example.",
                                        ".env.example", action="Create an example with variable names and empty values.",
                                        edits=[Edit(".env.example", None, example)]))
        if not missing_only and not any(re.fullmatch(r"(?:licen[cs]e|copying|unlicense)(?:[.-].+)?", name) for name in names):
            findings.append(Finding("publication", "ADVISORY", "License not detected",
                                    "No conventional root license file was found.",
                                    action="The maintainers must decide whether and how to license distribution."))
        if not revision and absent(".gitignore"):
            findings.append(Finding("hygiene", "ADVISORY", "No root ignore file",
                                    "An ignore rule can prevent common local credential files from being added.",
                                    ".gitignore", edits=[Edit(".gitignore", None, ".env\n.env.*\n!.env.example\n")]))
    if missing_only:
        findings = [finding for finding in findings if finding.title.startswith("Missing ")
                    or finding.title == "No root ignore file"]
    return findings, texts, evidence, coverage, dismissed


def history(repo, categories, identifiers, limit, file_limit, file_bytes, excludes, identity):
    revisions = repo.git("rev-list", "--all", "--max-count=" + str(limit + 1), local_objects=True).splitlines()
    found, checked = [], set()
    scanned, visited, unavailable = 0, 0, 0
    for revision in revisions[:limit]:
        if visited >= file_limit:
            break
        scanned += 1
        commit = decode(revision)
        for path, (mode, oid) in inventory(repo, commit).items():
            if visited >= file_limit:
                break
            if (mode in (b"120000", b"160000") or (path, oid) in checked
                    or any(fnmatch.fnmatchcase(path, pattern) for pattern in excludes)):
                continue
            checked.add((path, oid))
            visited += 1
            try:
                text, _ = blob(repo, oid, file_bytes)
            except SmartError:
                unavailable += 1
                continue
            if sensitive_filename(path, ()):
                found.append(Finding("privacy", "REVIEW_REQUIRED", "Historical sensitive filename",
                                     "A historical file matches a sensitive filename rule.", path,
                                     source="Local history scan", action="Inspect locally and rotate exposed credentials.",
                                     commit=commit))
            if text is not None:
                result, _, _ = inspect_text(path, text, categories, identifiers, (), identity, commit)
                found.extend(result)
    return found, {"commits": scanned, "path_blobs": visited, "unavailable": unavailable, "limited": len(revisions) > scanned or visited >= file_limit,
                   "shallow": repo.git("rev-parse", "--is-shallow-repository").strip() == b"true"}
