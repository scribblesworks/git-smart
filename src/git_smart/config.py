"""Load trusted user settings and select a backend."""

import os
import tomllib
from pathlib import Path

from .git import SmartError
from .personality import MODES, SOURCES


def config_path():
    return Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config") / "git-smart/config.toml"


def read_config():
    path = config_path()
    return tomllib.loads(path.read_text()) if path.exists() else {}


def personality_settings(override):
    try:
        config = read_config().get("ui", {})
        mode = config.get("personality", "agent86")
        source = config.get("personality_source", "hybrid")
    except (OSError, ValueError, AttributeError):
        mode, source = "agent86", "hybrid"
    return override or (mode if mode in MODES else "agent86"), (
        source if source in SOURCES else "hybrid"
    )


def settings(action, args):
    try:
        config = read_config()
        general = config.get("general", {})
        command = config.get("smart" if action == "batch" else f"smart_{action}", {})
        name = (args.backend or os.getenv("GIT_SMART_BACKEND")
                or command.get("backend") or general.get("backend", "codex"))
        options = config.get("backends", {}).get(name, {}).copy()
        model = args.model or os.getenv("GIT_SMART_MODEL") or command.get("model")
        if model:
            options["model"] = model
        limit = int(os.getenv("GIT_SMART_CONTEXT_BYTES") or general.get("context_bytes", 64000))
        exclusions = general.get("exclude", [])
        if limit < 1 or not isinstance(exclusions, list) or not all(isinstance(item, str) for item in exclusions):
            raise ValueError
        return name, options, limit, exclusions
    except (ValueError, TypeError, OSError, AttributeError) as exc:
        raise SmartError("Invalid user configuration.") from exc


def batch_settings():
    try:
        config = read_config()
        options = config.get("smart", {})
        mode = options.get("mode", "interactive")
        publish = options.get("push", {})
        enabled = publish.get("enabled", False)
        include = publish.get("allow_existing_unpublished_commits", False)
        remote = publish.get("remote", "origin")
        maximum = options.get("max_commits")
        repairs = options.get("plan_repair_attempts", 2)
        if (mode not in ("interactive", "auto") or type(enabled) is not bool
                or type(include) is not bool or not isinstance(remote, str)
                or type(repairs) is not int or not 0 <= repairs <= 5
                or (maximum is not None and (type(maximum) is not int or maximum < 1))):
            raise ValueError
        return mode, maximum, enabled, include, remote, repairs
    except (ValueError, TypeError, OSError, AttributeError) as exc:
        raise SmartError("Invalid batch configuration.") from exc
