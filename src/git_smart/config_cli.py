"""Local configuration commands. This entry point does not open a repository."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from . import config_file, ui
from .backends import backend
from .config import config_path, effective, parse_config, settings
from .git import SmartError
from .screens import Screens
from .terminal import external
from .safety import contains_secret
from .settings_registry import BACKEND_LABELS, SETTINGS, persistent, validate_setting

MENU = {
    "appearance": ("ui.",),
    "repository review": ("review.",),
    "backend": ("general.", "backends.", "smart.backend", "smart.model", "smart_add.", "smart_commit.", "smart.reasoning_effort",
                "smart.repair_reasoning_effort", "smart.regenerate_reasoning_effort"),
    "automatic execution": ("smart.mode", "smart.max_commits", "smart.plan_repair_attempts"),
    "publication": ("smart.push.",),
    "warning policy": ("smart.warnings.",),
}


def display(key, value):
    if value is None:
        return None
    if SETTINGS[key].sensitive or contains_secret(value):
        return "[redacted]"
    return value


def inspection(config, key):
    user, source = persistent(config, key)
    value, effective_source = effective(config, key)
    return {"key": key, "value": display(key, value), "source": effective_source,
            "persistent_value": display(key, user), "persistent_source": source,
            "default": display(key, SETTINGS[key].default)}


def formatted(value):
    return json.dumps(value, ensure_ascii=False) if value is not None else "unset"


def inspect(path, keys, as_json, single=False):
    config = config_file.validate(config_file.load(path)[0])
    entries = [inspection(config, key) for key in keys]
    if as_json:
        print(json.dumps(entries[0] if single else {"path": str(path), "settings": entries}))
        return
    if not single:
        print("Git Smart Configuration")
    for entry in entries:
        print(f"{entry['key']} = {formatted(entry['value'])} ({entry['source']})")
        if entry["source"] != entry["persistent_source"]:
            print(f"  Saved value: {formatted(entry['persistent_value'])} ({entry['persistent_source']})")
    if not single:
        print(f"Configuration file: {path}")


def authorize(setting, old, new, approved):
    if (old == new or not setting.authorization or (setting.kind is bool and not new)
            or (setting.label == "Batch mode" and new == "interactive")):
        return
    print(setting.authorization, file=sys.stderr)
    if approved:
        return
    if sys.stdin.isatty() and sys.stdout.isatty():
        if ui.ask("Save this setting? [y/N]: ", "n").lower() in ("y", "yes"):
            return
    raise SmartError("Explicit authorization is required. Use --yes to approve the change.")


def change(path, key, operation, value=None, *, approved=False):
    before, identity = config_file.load(path)
    config = config_file.validate(before)
    setting = SETTINGS[key]
    old = persistent(config, key)[0]
    if operation == "toggle":
        if setting.kind is not bool:
            raise SmartError(f"{setting.label} is not a boolean setting.")
        new = not old
    elif operation == "reset":
        new = setting.default
    else:
        new = validate_setting(key, setting.parse(value))
    if operation == "reset" and key.endswith(".backend") and new is None:
        new = persistent(config, "general.backend")[0]
    authorize(setting, old, new, approved)
    updated = config_file.update(before, key, new, reset=operation == "reset")
    config_file.save(path, before, identity, updated)
    def label(value):
        if setting.kind is bool:
            return "enabled" if value else "disabled"
        return formatted(display(key, value))

    print(f"{setting.label}: {label(old)} → {label(new)}")
    print("Configuration saved." if updated != before else "Configuration is already current.")
    if setting.env and setting.env in os.environ:
        print(f"{setting.env} still overrides this setting for the current environment.")


def configured_editor():
    if os.getenv("GIT_EDITOR"):
        return os.environ["GIT_EDITOR"]
    try:
        result = subprocess.run(["git", "config", "--global", "--get", "core.editor"],
                                capture_output=True, text=True, check=False)
        if not result.returncode and result.stdout.strip():
            return result.stdout.strip()
    except OSError:
        pass
    return os.getenv("VISUAL") or os.getenv("EDITOR") or "vi"


def edit(path, approved, *, screens=None):
    before, identity = config_file.load(path)
    editor = configured_editor()
    draft_text = before if identity is not None else config_file.default_template()
    with config_file.temporary(path, draft_text, None) as draft:
        with external(screens=screens, restore_cursor=True):
            result = subprocess.run(["sh", "-c", editor + ' "$@"', "git-smart-config", str(draft)],
                                    cwd=path.parent, check=False)
        if result.returncode:
            raise SmartError("Configuration editor failed.")
        after, _ = config_file.load(draft)
        new_config = config_file.validate(after)
        try:
            old_config = parse_config(before)
        except SmartError:
            old_config = {}
        for key, setting in SETTINGS.items():
            try:
                previous = persistent(old_config, key)[0]
            except SmartError:
                previous = setting.default
            authorize(setting, previous, persistent(new_config, key)[0], approved)
        config_file.save(path, before, identity, after, create=True)
    print("Configuration saved.")


def reasoning_choices(config, key):
    if not key.endswith("reasoning_effort"):
        return SETTINGS[key].choices
    section = key.split(".")[0]
    operation = {"smart_add": "add", "smart_commit": "commit", "review": "review"}.get(section, "batch")
    cli = SimpleNamespace(backend=key.split(".")[1] if section == "backends" else None, model=None)
    name, options, _, _ = settings(operation, cli, config)
    if section == "backends":
        options["model"] = persistent(config, f"backends.{name}.model")[0]
    capability = backend(name, options).reasoning("auto") if name != "disabled" else None
    choices = SETTINGS[key].choices
    if capability is not None and capability.supported is not None:
        return tuple(value for value in choices if value in (*capability.supported, "auto", "inherit"))
    return choices


def menu(path):
    section = "appearance"
    initial = config_file.validate(config_file.load(path)[0])
    with Screens(effective(initial, "ui.navigation_style")[0]) as screens:
        notice = ""
        while True:
            config = config_file.validate(config_file.load(path)[0])
            keys = [key for key in SETTINGS if any(key.startswith(prefix) for prefix in MENU[section])]

            def render(out):
                out.heading("Configuration")
                out.heading(section.title(), blank=True)
                for number, key in enumerate(keys, 1):
                    setting = SETTINGS[key]
                    item = inspection(config, key)
                    override = f" ({item['source']} overrides)" if item["source"] != item["persistent_source"] else ""
                    out.text(f"{setting.label} = {formatted(item['persistent_value'])}{override}",
                             prefix=f"[{number}] ")
                out.actions((("U", "Appearance"), ("B", "Backend"), ("R", "Repository review"), ("A", "Automatic execution"),
                             ("P", "Publication"), ("W", "Warning policy"), ("E", "Edit file"),
                             ("Q", "Exit")))
                if notice:
                    out.text(notice)

            choice = screens.ask(render, "Selection [Q]: ", "q", key=section).lower()
            notice = ""
            if choice == "q":
                return
            if choice in MENU_KEYS:
                section = MENU_KEYS[choice]
                continue
            try:
                if choice == "e":
                    edit(path, False, screens=screens)
                elif choice.isascii() and choice.isdecimal() and len(choice) < 4 and 1 <= int(choice) <= len(keys):
                    key = keys[int(choice) - 1]
                    setting = SETTINGS[key]
                    if setting.kind is bool:
                        with screens.suspended():
                            change(path, key, "toggle")
                    else:
                        choices = reasoning_choices(config, key)
                        reasoning = key.endswith("reasoning_effort")
                        backend_choice = key.endswith(".backend")
                        numbered = reasoning or backend_choice or key.startswith(("ui.diff.", "review.")) and bool(choices)
                        def setting_view(out):
                            out.heading(setting.label)
                            out.text(f"Current saved value: {formatted(inspection(config, key)['persistent_value'])}")
                            if numbered:
                                for number, option in enumerate(choices, 1):
                                    out.text(BACKEND_LABELS.get(option, option), prefix=f"[{number}] ")
                            if reasoning:
                                out.text("Higher effort can increase latency and token usage. Model support can vary.")
                            elif choices and not numbered:
                                out.text("Choices: " + ", ".join(choices))
                        value = screens.ask(setting_view, "New value [leave blank to cancel]: ", "", key=key)
                        if numbered and len(value) < 3 and value.isdecimal() and 1 <= int(value) <= len(choices):
                            value = choices[int(value) - 1]
                        if value and value.lower() != "q":
                            with screens.suspended():
                                change(path, key, "set", value)
                else:
                    notice = "Choose a setting number or an available action."
            except SmartError as exc:
                notice = str(exc)


MENU_KEYS = dict(r="repository review", u="appearance", b="backend", a="automatic execution", p="publication", w="warning policy")


def main(argv):
    options = argparse.ArgumentParser(prog="git smart config", description="Manage trusted user settings locally.",
                                      epilog="Warning policy: info and advisory permit execution. review_required "
                                             "requires group approval. Sensitive-content safeguards are mandatory.")
    commands = options.add_subparsers(dest="operation")
    commands.add_parser("privacy-profile", help="fill unset review privacy settings with local identifiers")
    for name in ("list", "get", "set", "toggle", "reset", "path", "edit"):
        command = commands.add_parser(name)
        if name in ("get", "set", "toggle", "reset"):
            command.add_argument("key", metavar="KEY", help="canonical setting name from config list")
        if name == "set":
            command.add_argument("value")
        if name in ("list", "get"):
            command.add_argument("--json", action="store_true")
        if name in ("set", "toggle", "reset", "edit"):
            command.add_argument("--yes", action="store_true", help="authorize security-sensitive changes")
    args = options.parse_args(argv)
    try:
        path = config_path()
        if hasattr(args, "key") and args.key not in SETTINGS:
            raise SmartError("Unknown setting. Use git sm config list to see supported keys.")
        if args.operation == "path":
            print(path)
        elif args.operation == "privacy-profile":
            before, identity = config_file.load(path)
            contents = config_file.add_privacy_profile(before, Path.home())
            config_file.save(path, before, identity, contents)
            print("Basic privacy profile saved." if contents != before else "Privacy profile unchanged.")
        elif args.operation == "edit":
            edit(path, args.yes)
        elif args.operation in ("set", "toggle", "reset"):
            change(path, args.key, args.operation, getattr(args, "value", None), approved=args.yes)
        elif args.operation == "get":
            inspect(path, (args.key,), args.json, single=True)
        elif args.operation == "list" or not (sys.stdin.isatty() and sys.stdout.isatty()):
            inspect(path, SETTINGS, getattr(args, "json", False))
        else:
            menu(path)
        return 0
    except (SmartError, OSError) as exc:
        error = str(exc) if isinstance(exc, SmartError) else "Could not access the user configuration."
        print(f"Error: {error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nConfiguration cancelled.", file=sys.stderr)
        return 130
