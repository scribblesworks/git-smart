"""Load trusted user settings and select a backend."""

import os
import tomllib
from pathlib import Path

from . import effort
from .git import SmartError
from .settings_registry import SETTINGS, persistent, validate_setting


def config_path():
    return Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config").absolute() / "git-smart/config.toml"


def parse_config(contents):
    try:
        return tomllib.loads(contents)
    except (UnicodeError, ValueError) as exc:
        raise SmartError("Invalid TOML in user configuration.") from exc


def read_config():
    try:
        return parse_config(config_path().read_bytes().decode("utf-8"))
    except FileNotFoundError:
        return {}
    except (UnicodeError, OSError) as exc:
        raise SmartError("Could not read user configuration.") from exc


def effective(config, key, override=None):
    setting = SETTINGS[key]
    if override is not None:
        return validate_setting(key, override), "command line"
    if setting.env and setting.env in os.environ:
        try:
            return validate_setting(key, setting.parse(os.environ[setting.env])), setting.env
        except SmartError as exc:
            raise SmartError(f"Invalid value in {setting.env}. {exc}") from exc
    return persistent(config, key)


def ui_settings(args, config):
    return {key.removeprefix("ui."): effective(
        config, key, getattr(args, setting.flag.replace("-", "_"), None)
    )[0] for key, setting in SETTINGS.items() if key.startswith("ui.")}


def settings(action, args, config):
    section = "smart" if action == "batch" else "review" if action == "review" else f"smart_{action}"
    name = effective(config, f"{section}.backend", args.backend)[0]
    if name in (None, "inherit"):
        name = persistent(config, "general.backend")[0]
    options = {}
    prefix = f"backends.{name}."
    for key in SETTINGS:
        if key.startswith(prefix):
            value = persistent(config, key)[0]
            if value is not None:
                options[key.removeprefix(prefix)] = value
    model = effective(config, f"{section}.model", args.model)[0]
    if model:
        options["model"] = model
    return name, options, effective(config, "general.context_bytes")[0], persistent(config, "general.exclude")[0]


def batch_settings(config):
    return tuple(persistent(config, key)[0] for key in (
        "smart.mode", "smart.max_commits", "smart.push.enabled",
        "smart.push.allow_existing_unpublished_commits", "smart.push.remote", "smart.plan_repair_attempts",
    ))


def warning_settings(config):
    return {key.removeprefix("smart.warnings."): persistent(config, key)[0]
            for key in SETTINGS if key.startswith("smart.warnings.")}


def reasoning(config, backend, operation, args, *, batch_regeneration=False):
    """Resolve a preference without consulting the selected provider."""
    if backend == "disabled":
        return "none", False
    key = effort.KEYS[operation]
    if operation == "regenerate" and not batch_regeneration:
        key = "smart_commit.regenerate_reasoning_effort"
    flags = {"repair": "repair_effort", "regenerate": "regenerate_effort"}
    override = getattr(args, flags.get(operation, "effort"), None)
    specific = f"GIT_SMART_{operation.upper()}_EFFORT"
    env = os.getenv(specific) or os.getenv("GIT_SMART_REASONING_EFFORT")
    if env and override is None:
        validate_setting(key, env)
    saved, source = persistent(config, key)
    backend_key = f"backends.{backend}.reasoning_effort"
    default, backend_source = persistent(config, backend_key)
    value = override or env or (saved if source == "user configuration" else None)
    explicit = value is not None and value not in ("inherit", "auto")
    if value == "inherit":
        return (SETTINGS[backend_key].default if default == "inherit" else default), False
    if value is not None:
        return value, explicit
    if backend_source == "user configuration":
        return (SETTINGS[backend_key].default if default == "inherit" else default), default not in ("auto", "inherit")
    return effort.DEFAULTS[operation] if backend in ("codex", "claude") else "auto", False
