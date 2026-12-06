"""Comment-preserving edits and optimistic atomic saves for the user TOML file."""

import copy
import fcntl
import getpass
import json
import os
import re
import socket
import stat
from contextlib import contextmanager
from tempfile import NamedTemporaryFile

from .config import parse_config
from .git import SmartError
from .settings_registry import SETTINGS, persistent, validate_setting

SCALAR = r'(?:true|false|[+-]?[0-9][0-9_.eE+-]*|"(?:[^"\\]|\\.)*"|\'[^\']*\')'
# Match the common single-line array layout. Full-file validation below
# rejects misleading delimiters or edits that change another setting.
VALUE = rf"(?:{SCALAR}|\[(?:{SCALAR}|[ \t,])*\])"



def load(path):
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as file:
            info = os.fstat(file.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise SmartError("Configuration must be a regular file.")
            return file.read().decode("utf-8"), (info.st_dev, info.st_ino, stat.S_IMODE(info.st_mode))
    except FileNotFoundError:
        return "", None
    except (OSError, UnicodeError) as exc:
        raise SmartError("Could not open the user configuration as a regular UTF-8 file.") from exc


def validate(contents):
    config = parse_config(contents)
    for key in SETTINGS:
        persistent(config, key)
    return config


def add_privacy_profile(contents, home):
    config = validate(contents)
    try:
        username = getpass.getuser()
    except (KeyError, OSError):
        username = ""
    hostname = socket.gethostname()
    candidates = {
        "usernames": username,
        "hostnames": hostname if hostname.lower() not in ("localhost", "localhost.localdomain") else "",
        "paths": str(home).rstrip("/") + "/" if home.parent != home else "",
    }
    for category, value in candidates.items():
        key = f"review.privacy.{category}"
        if 2 <= len(value) <= 512 and value.isprintable() and persistent(config, key)[1] == "default":
            contents = update(contents, key, [value])
    return contents


def toml_value(value):
    # JSON represents the managed scalar types and string arrays validly in TOML.
    return json.dumps(value, ensure_ascii=False)


def default_template():
    sections = {}
    for key, setting in SETTINGS.items():
        section, _, name = key.rpartition(".")
        value = toml_value(setting.default) if setting.default is not None else "(unset)"
        sections.setdefault(section, []).append(f"# {name} = {value}")
    return "# Git Smart user configuration\n" + "".join(
        f"\n[{section}]\n" + "\n".join(lines) + "\n" for section, lines in sections.items()
    )


def update(contents, key, value, *, reset=False):
    original = validate(contents)
    desired = copy.deepcopy(original)
    *parts, name = key.split(".")
    node = desired
    for part in parts:
        if reset and part not in node:
            return contents
        node = node.setdefault(part, {})
    if reset and name not in node:
        return contents
    if reset:
        del node[name]
    else:
        value = validate_setting(key, value)
        if name in node and node[name] == value:
            return contents
        node[name] = value
    section = ".".join(parts)
    newline = "\r\n" if "\r\n" in contents else "\n"
    lines = contents.splitlines(keepends=True)
    candidates = []
    assignment = re.compile(rf"^([ \t]*)(?:{re.escape(key)}|{re.escape(name)})([ \t]*=[ \t]*)"
                            rf"({VALUE})([ \t]*(?:#.*)?)(\r?\n)?$")
    for index, line in enumerate(lines):
        match = assignment.fullmatch(line)
        if match:
            indent, _, _, trailing, ending = match.groups()
            if reset:
                replacement = indent + trailing.lstrip() + (ending or "") if "#" in trailing else ""
            else:
                start, end = match.span(3)
                replacement = line[:start] + toml_value(value) + line[end:]
            candidates.append("".join([*lines[:index], replacement, *lines[index + 1:]]))
        if not reset and re.fullmatch(rf"[ \t]*\[{re.escape(section)}\][ \t]*(?:#.*)?(?:\r?\n)?", line):
            separator = "" if line.endswith("\n") else newline
            candidates.append("".join([*lines[:index + 1], separator,
                                       f"{name} = {toml_value(value)}{newline}", *lines[index + 1:]]))
    if not reset:
        separator = "" if not contents else newline if contents.endswith("\n") else newline * 2
        candidates.append(f"{contents}{separator}[{section}]{newline}{name} = {toml_value(value)}{newline}")
    for candidate in candidates:
        try:
            parsed = validate(candidate)
        except SmartError:
            continue
        # Check the entire document, including unknown keys. Text resembling a
        # table or assignment inside a multiline value cannot pass this check.
        if parsed == desired:
            return candidate
    raise SmartError("This TOML layout cannot be safely changed in place. Use git sm config edit.")


@contextmanager
def temporary(path, contents, identity):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, prefix=".git-smart-", suffix=".toml",
                            mode="w", encoding="utf-8", newline="", delete=False) as file:
        candidate = path.parent / os.path.basename(file.name)
        try:
            os.fchmod(file.fileno(), identity[2] if identity else 0o600)
            file.write(contents)
            file.flush()
            os.fsync(file.fileno())
            yield candidate
        finally:
            candidate.unlink(missing_ok=True)


def save(path, before, identity, contents, *, create=False):
    validate(contents)
    if contents == before and (identity is not None or not create):
        return
    try:
        with temporary(path, contents, identity) as candidate:
            lock = path.with_name(path.name + ".lock")
            fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
            with os.fdopen(fd, "rb") as handle:
                if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                    raise SmartError("The configuration lock must be a regular file.")
                fcntl.flock(handle, fcntl.LOCK_EX)
                if load(path) != (before, identity):
                    raise SmartError("Configuration changed concurrently. Reload it and try again.")
                os.replace(candidate, path)
                directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
    except OSError as exc:
        raise SmartError("Could not save the user configuration.") from exc
