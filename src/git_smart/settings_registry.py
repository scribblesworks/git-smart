"""Canonical settings shared by runtime loading and local configuration tools."""

import re
import tomllib
from dataclasses import dataclass, replace
from urllib.parse import urlsplit

from .git import SmartError
from . import effort
from .personality import MODES, SOURCES
from .warning_policy import DEFAULTS, LEVELS

BACKEND_LABELS = {
    "codex": "Codex CLI", "claude": "Claude Code CLI", "ollama": "Ollama",
    "openai_compatible": "OpenAI-compatible API / LiteLLM",
    "disabled": "Disabled (deterministic operations only)",
}
BACKENDS = tuple(BACKEND_LABELS)


@dataclass(frozen=True)
class Setting:
    kind: type
    default: object
    label: str
    choices: tuple = ()
    bounds: tuple | None = None
    env: str = ""
    flag: str = ""
    sensitive: bool = False
    authorization: str = ""

    def parse(self, value):
        if self.kind is str:
            return self.validate(value)
        if self.kind is bool:
            normalized = value.lower()
            if normalized in ("true", "false", "1", "0", "yes", "no", "on", "off"):
                return normalized in ("true", "1", "yes", "on")
        try:
            return self.validate(tomllib.loads("value = " + value)["value"])
        except (ValueError, KeyError) as exc:
            raise SmartError(f"{self.label} requires a valid {self.kind.__name__}.") from exc

    def validate(self, value):
        if value == "none" and "disabled" in self.choices:
            value = "disabled"
        valid = type(value) is self.kind or (self.kind is float and type(value) is int)
        if valid and self.kind is str:
            valid = bool(value) and all(char.isprintable() for char in value)
        if valid and self.kind is list:
            valid = all(isinstance(item, str) for item in value)
        if valid and self.choices:
            if value not in self.choices:
                raise SmartError(f"{self.label} must be one of: {', '.join(self.choices)}.")
        if valid and self.bounds:
            lowest, highest = self.bounds
            if not lowest <= value <= highest:
                raise SmartError(f"{self.label} must be between {lowest} and {highest}.")
        if not valid:
            raise SmartError(f"{self.label} requires a valid {self.kind.__name__}.")
        return value


def boolean(default, label, env="", flag="", authorization=""):
    return Setting(bool, default, label, env=env, flag=flag, authorization=authorization)


SETTINGS = {
    "review.profile": Setting(str, "general", "Review profile", ("general", "public-ready")),
    "review.history": boolean(False, "Scan local history"),
    "review.file_limit": Setting(int, 2000, "Local file budget", bounds=(1, 20000)),
    "review.file_bytes": Setting(int, 65536, "Bytes per local file", bounds=(1024, 1048576)),
    "review.history_limit": Setting(int, 100, "History commit budget", bounds=(1, 1000)),
    "review.exclude": Setting(list, [], "Review path patterns"),
    "review.privacy.exceptions": Setting(list, [], "Exact privacy exception fingerprints"),
    "review.documentation.writing_standard": Setting(
        str, "asd-ste100", "Writing standard", ("asd-ste100", "plain", "project")),
    "review.documentation.writing_review": boolean(True, "Review writing style"),
    "review.documentation.instructions_file": Setting(str, None, "Optional writing instructions file", sensitive=True),
    "ui.personality": Setting(str, "agent86", "Personality", MODES,
                             env="GIT_SMART_PERSONALITY", flag="personality"),
    "ui.personality_source": Setting(str, "hybrid", "Personality source", SOURCES,
                                    env="GIT_SMART_PERSONALITY_SOURCE", flag="personality-source"),
    "ui.personality_frequency": Setting(str, "normal", "Personality frequency", ("subtle", "normal", "frequent"),
                                       env="GIT_SMART_PERSONALITY_FREQUENCY", flag="personality-frequency"),
    "ui.spinner": boolean(True, "Activity spinner", "GIT_SMART_SPINNER", "spinner"),
    "ui.terminal_title": boolean(True, "Terminal title animation", "GIT_SMART_TERMINAL_TITLE", "title"),
    "ui.show_elapsed_time": boolean(True, "Elapsed time", "GIT_SMART_SHOW_ELAPSED_TIME", "elapsed-time"),
    "ui.navigation_style": Setting(str, "screen", "Interactive navigation", ("screen", "append"),
                                   flag="navigation-style"),
    "ui.file_list_limit": Setting(int, 6, "Plan file list limit", bounds=(1, 100), flag="file-list-limit"),
    "ui.diff.style": Setting(str, "standard", "Diff style", ("standard", "word"),
                            env="GIT_SMART_DIFF_STYLE", flag="diff-style"),
    "ui.diff.color": Setting(str, "auto", "Diff color", ("auto", "always", "never"),
                            env="GIT_SMART_DIFF_COLOR", flag="diff-color"),
    "ui.diff.renderer": Setting(str, "auto", "Diff renderer", ("auto", "builtin", "external"),
                               env="GIT_SMART_DIFF_RENDERER", flag="diff-renderer"),
    "general.backend": Setting(str, "codex", "Default backend", BACKENDS, env="GIT_SMART_BACKEND",
                               flag="backend", authorization="Changes where repository context may be sent."),
    "general.context_bytes": Setting(int, 64000, "Context limit", bounds=(1, 2**63 - 1),
                                     env="GIT_SMART_CONTEXT_BYTES"),
    "general.exclude": Setting(list, [], "Sensitive path patterns", sensitive=True,
                               authorization="Changes your additional sensitive-path restrictions."),
    "smart.mode": Setting(str, "interactive", "Batch mode", ("interactive", "auto"),
                          authorization="Automatic mode can create local commits without prompts."),
    "smart.max_commits": Setting(int, None, "Commit limit", bounds=(1, 2**63 - 1), flag="max-commits"),
    "smart.plan_repair_attempts": Setting(int, 2, "Plan repair attempts", bounds=(0, 5), flag="repair-attempts"),
    "smart.push.enabled": boolean(False, "Publication", authorization="Allows publishing commits to a Git remote."),
    "smart.push.remote": Setting(str, "origin", "Publication remote", flag="remote",
                                 authorization="Changes the remote used when publication is enabled."),
    "smart.push.allow_existing_unpublished_commits": boolean(
        False, "Publish existing commits", authorization="Can publish earlier local commits without prompting."),
    "backends.codex.command": Setting(str, "codex", "Codex executable", sensitive=True,
                                      authorization="Changes the executable used for Codex requests."),
    "backends.openai_compatible.base_url": Setting(
        str, None, "Compatible API URL", sensitive=True, authorization="Changes where repository context may be sent."),
    "backends.openai_compatible.api_key_env": Setting(
        str, "GIT_SMART_API_KEY", "API credential variable name", sensitive=True,
        authorization="Changes the environment variable used for API authentication."),
    "backends.openai_compatible.response_format": Setting(
        str, "json_schema", "Compatible API response format", ("json_schema", "json_object")),
}
SETTINGS["backends.claude.command"] = Setting(
    str, "claude", "Claude Code executable", sensitive=True,
    authorization="Changes the executable used for Claude Code requests.",
)
for field, default in (("base_url", "http://127.0.0.1:11434/v1"),
                       ("api_key_env", "GIT_SMART_OLLAMA_API_KEY"),
                       ("response_format", "json_object")):
    SETTINGS[f"backends.ollama.{field}"] = replace(SETTINGS[f"backends.openai_compatible.{field}"], default=default)

for category, default in DEFAULTS.items():
    SETTINGS[f"smart.warnings.{category}"] = Setting(
        str, default, category.replace("_", " ").capitalize() + " severity", LEVELS,
    )

for operation, key in effort.KEYS.items():
    SETTINGS[key] = Setting(str, effort.DEFAULTS[operation],
                            operation.replace("batch", "batch planning").capitalize() + " reasoning effort",
                            effort.VALUES)
SETTINGS["smart_commit.regenerate_reasoning_effort"] = Setting(
    str, "low", "Commit regeneration reasoning effort", effort.VALUES,
)
for name in (provider for provider in BACKENDS if provider != "disabled"):
    SETTINGS[f"backends.{name}.reasoning_effort"] = Setting(
        str, "medium" if name in ("codex", "claude") else "auto", "Backend reasoning effort", effort.VALUES,
    )
for name in ("openai_compatible", "ollama"):
    SETTINGS[f"backends.{name}.reasoning_profiles"] = Setting(list, [], "Model reasoning profiles")

for section in ("smart", "smart_add", "smart_commit", "review"):
    SETTINGS[f"{section}.backend"] = Setting(
        str, "inherit" if section == "review" else None, "Command backend",
        (*BACKENDS, "inherit") if section == "review" else BACKENDS, env="GIT_SMART_BACKEND", flag="backend",
        authorization="Changes where repository context may be sent.",
    )
    SETTINGS[f"{section}.model"] = Setting(str, None, "Command model", env="GIT_SMART_MODEL", flag="model")
for name in (provider for provider in BACKENDS if provider != "disabled"):
    section = f"backends.{name}"
    SETTINGS[f"{section}.model"] = Setting(str, None, "Backend model")
    SETTINGS[f"{section}.timeout"] = Setting(float, 120, "Backend timeout", bounds=(0.001, 3600))
    SETTINGS[f"{section}.retries"] = Setting(int, 0, "Transport retries", bounds=(0, 5))


PRIVACY_KEYS = ("names", "usernames", "hostnames", "paths", "ip_addresses", "email_addresses",
                "domains", "repositories", "literals")
for key in PRIVACY_KEYS:
    SETTINGS[f"review.privacy.{key}"] = Setting(list, [], key.replace("_", " ").title(), sensitive=True)


MISSING = object()


def get_value(config, key):
    value = config
    for part in key.split("."):
        if not isinstance(value, dict):
            raise SmartError("A configuration section must be a table.")
        if part not in value:
            return MISSING
        value = value[part]
    return value


def validate_setting(key, value):
    value = SETTINGS[key].validate(value)
    if key.endswith(".reasoning_profiles"):
        effort.profiles(value)
    if key.endswith(".base_url"):
        try:
            url = urlsplit(value)
            if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
                    or url.query or url.fragment):
                raise ValueError
        except ValueError as exc:
            raise SmartError("Use an HTTP(S) endpoint without credentials, query, or fragment.") from exc
    if key.endswith(".api_key_env") and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value):
        raise SmartError("Use an environment variable name for API authentication.")
    if key == "smart.push.remote" and not re.fullmatch(r"[A-Za-z0-9_.][A-Za-z0-9_./-]*", value):
        raise SmartError("Use a Git remote name.")
    return value


def persistent(config, key):
    value = get_value(config, key)
    if value is MISSING:
        return SETTINGS[key].default, "default"
    return validate_setting(key, value), "user configuration"
