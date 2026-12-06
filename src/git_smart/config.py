"""Load trusted user settings and select a backend."""

import os
import tomllib
from pathlib import Path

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
    section = "smart" if action == "batch" else f"smart_{action}"
    name = effective(config, f"{section}.backend", args.backend)[0]
    if name is None:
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
