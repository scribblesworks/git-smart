"""Local installer and backend diagnostics. No inference or login requests."""

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, build_opener

from . import config_file, ui
from .backends.openai_compatible import NoRedirect
from .safety import contains_secret
from .config import config_path, effective, read_config
from .git import SmartError
from .settings_registry import BACKEND_LABELS, BACKENDS, persistent, validate_setting

ALIASES = {"smart-add": "add", "sa": "add", "smart-commit": "commit",
           "sc": "commit", "smart": "batch", "sm": "batch", "smart-review": "review", "sr": "review"}


def alias_value(action):
    return f'!GIT_SMART_INSTALLED=1 exec "$HOME/.local/bin/git-smart-{action}"'


def git(*args):
    return subprocess.run(["git", *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True, check=False)


def alias_entries(key):
    result = git("config", "--global", "--includes", "--get-all", f"alias.{key}")
    if result.returncode not in (0, 1):
        raise SmartError("Could not inspect global Git aliases.")
    return result.stdout.splitlines()


def detected(config):
    return {name: bool(shutil.which(persistent(config, f"backends.{name}.command")[0]))
            for name in ("codex", "claude")} | {"ollama": bool(shutil.which("ollama"))}


def show_checks(out, available):
    out.heading("Checking environment", blank=True)
    out.blank()
    for label in ("Python available", "Git available"):
        out.text(label, prefix="  ✓ ", prefix_role="success")
    for name, found in available.items():
        label = BACKEND_LABELS[name]
        if not found:
            out.text(f"{label} executable not detected", prefix="  · ", role="file")
        else:
            suffix = "authentication unknown" if name in ("codex", "claude") else "service not checked"
            out.text(f"{label} detected ({suffix})", prefix="  ✓ ", prefix_role="success")


def choose(out, title, choices, default):
    out.heading(title, blank=True)
    out.blank()
    for index, choice in enumerate(choices, 1):
        out.text(choice, prefix=f"  [{index}]  ", prefix_role="key")
    out.blank()
    while True:
        answer = ui.ask(f"Selection [{default + 1}]: ", str(default + 1))
        if answer.lower() == "q":
            raise SmartError("Installation cancelled.")
        if answer in {str(index) for index in range(1, len(choices) + 1)}:
            return int(answer) - 1
        out.text("Enter a choice number or Q to cancel.")


def local_models(url):
    try:
        endpoint = urlsplit(url)
        if (endpoint.scheme not in ("http", "https") or endpoint.hostname not in ("127.0.0.1", "::1", "localhost")
                or endpoint.username is not None or endpoint.query or endpoint.fragment
                or endpoint.path.rstrip("/") != "/v1"):
            return []
        address = endpoint._replace(path="/api/tags").geturl()
        with build_opener(ProxyHandler({}), NoRedirect()).open(address, timeout=1.5) as response:
            results = json.loads(response.read(131072))
        names = [item.get("name") for item in results.get("models", ()) if isinstance(item, dict)]
        return sorted({name for name in names if isinstance(name, str) and 0 < len(name) <= 120
                       and name.isprintable() and not contains_secret(name)})[:10]
    except (OSError, AttributeError, ValueError, TypeError):
        return []


def fresh_settings(args, out):
    available = detected({})
    show_checks(out, available)
    recommended = next((name for name in available if available[name]), "codex")
    candidates = [name for name in available if available[name]]
    interactive = not (args.defaults or args.non_interactive) and sys.stdin.isatty() and sys.stdout.isatty()
    selected = args.backend or recommended
    if interactive and not args.backend and len(candidates) != 1:
        choices = [label + (" (recommended)" if name == recommended and candidates else "")
                   for name, label in BACKEND_LABELS.items()]
        selected = BACKENDS[choose(out, "Choose your AI backend", choices, BACKENDS.index(recommended))]
    out.text(f"Selected backend: {BACKEND_LABELS[selected]}", prefix="  ")
    personality = "agent86"
    if interactive:
        personality = ("agent86", "classic")[choose(out, "Personality",
                       ("Agent 86 — occasional Get Smart humor", "Classic — straightforward output"), 0)]
    values = {"general.backend": selected, "ui.personality": personality, "ui.personality_source": "local"}
    if selected in ("ollama", "openai_compatible"):
        url = args.endpoint
        model = args.model
        if interactive and url is None:
            prompt = "Endpoint [http://127.0.0.1:11434/v1]: " if selected == "ollama" else "Endpoint [configure later]: "
            url = ui.ask(prompt)
        if url and url != "q":
            if contains_secret(url):
                raise SmartError("Enter an endpoint without credentials. Use an environment variable for tokens.")
            validate_setting(f"backends.{selected}.base_url", url)
        if interactive and model is None:
            models = local_models(url or "http://127.0.0.1:11434/v1") if selected == "ollama" else []
            if models:
                out.heading("Available local models", blank=True)
                for number, name in enumerate(models, 1):
                    out.text(name, prefix=f"  [{number}] ")
            model = ui.ask("Model name or number [configure later]: " if models
                           else "Model identifier [configure later]: ")
            if model in {str(index) for index in range(1, len(models) + 1)}:
                model = models[int(model) - 1]
        for field, value in (("base_url", url), ("model", model)):
            if value == "q":
                raise SmartError("Installation cancelled.")
            if value:
                key = f"backends.{selected}.{field}"
                values[key] = validate_setting(key, value)
    elif args.endpoint or args.model:
        if selected == "disabled":
            raise SmartError("A disabled backend does not take an endpoint or model.")
        if args.endpoint:
            raise SmartError("--endpoint requires an HTTP backend.")
        key = f"backends.{selected}.model"
        values[key] = validate_setting(key, args.model)
    return values


def install(root, argv):
    parser = argparse.ArgumentParser(prog="./install.sh", description="Install Git Smart for the current user.")
    parser.add_argument("--defaults", action="store_true", help="accept setup defaults without prompts")
    parser.add_argument("--non-interactive", action="store_true", help="disable setup prompts")
    parser.add_argument("--backend", choices=BACKENDS, help="select a backend for a fresh installation")
    parser.add_argument("--endpoint", help="HTTP backend URL without credentials, for fresh installations")
    parser.add_argument("--model", help="backend model for a fresh installation")
    parser.add_argument("--privacy-profile", action="store_true",
                        help="save the local hostname, username, and home path in unset review privacy settings")
    args = parser.parse_args(argv)
    out = ui.Display()
    try:
        path = config_path()
        fresh = not (path.exists() or path.is_symlink())
        home = Path.home()
        destination = home / ".local/bin"
        for key, action in ALIASES.items():
            entries = alias_entries(key)
            if entries and entries != [alias_value(action)]:
                raise SmartError(f"Conflicting Git alias {key}. Resolve it before installing.")
        actions = sorted(set(ALIASES.values()))
        for action in actions:
            target = destination / f"git-smart-{action}"
            if (target.exists() or target.is_symlink()) and (
                    not target.is_symlink() or target.readlink() != root / "bin" / target.name):
                raise SmartError(f"Conflicting executable {target.name}. Resolve it before installing.")
        out.heading("git-smart")
        out.text("Taking the KAOS out of your working tree.", role="file")
        values = fresh_settings(args, out) if fresh else {}
        out.heading("Installing git-smart" if fresh else "Updating git-smart", blank=True)
        out.blank()
        for action in actions:
            source = root / "bin" / f"git-smart-{action}"
            if not verify_launcher(source):
                raise SmartError(f"Could not verify launcher {source.name}.")
        destination.mkdir(parents=True, exist_ok=True)
        for action in actions:
            target = destination / f"git-smart-{action}"
            source = root / "bin" / target.name
            if not target.is_symlink():
                target.symlink_to(source)
        out.text("Application installed", prefix="  ✓ ", prefix_role="success")
        if fresh or args.privacy_profile:
            before, identity = config_file.load(path)
            if fresh != (identity is None):
                raise SmartError("Configuration changed during setup. Rerun the installer.")
            contents = before
            if fresh:
                contents = '# Git Smart user configuration\n'
                # Preserve the fresh install's existing additional secret filters.
                values["general.exclude"] = ["*.tfvars", "*.tfvars.json"]
                for key, value in values.items():
                    contents = config_file.update(contents, key, value)
            if args.privacy_profile:
                contents = config_file.add_privacy_profile(contents, home)
            config_file.save(path, before, identity, contents, create=fresh)
        out.text("Configuration saved" if fresh or (args.privacy_profile and contents != before)
                 else "Existing configuration preserved",
                 prefix="  ✓ ", prefix_role="success")
        for key, action in ALIASES.items():
            entries = alias_entries(key)
            if entries and entries != [alias_value(action)]:
                raise SmartError(f"Conflicting Git alias {key}. Resolve it before installing.")
            if not entries and git("config", "--global", f"alias.{key}", alias_value(action)).returncode:
                raise SmartError(f"Could not register Git alias {key}.")
            if git(key, "-h").returncode:
                raise SmartError(f"Could not verify Git alias {key}.")
        out.text("Git aliases registered", prefix="  ✓ ", prefix_role="success")
        out.heading("Installation complete.", blank=True)
        out.blank()
        for command, label in (("git sa", "Intelligently stage changes"), ("git sc", "Generate a commit message"),
                               ("git sm", "Plan and execute commits"), ("git sr", "Review and improve repositories"), ("git sm config", "Manage settings"),
                               ("git sm doctor", "Check backend setup")):
            out.text(label, prefix=f"  {command:<14}")
        if str(destination) not in os.get_exec_path():
            out.text(f"Add {destination} to PATH to run launchers directly.")
        if fresh:
            selected = values["general.backend"]
            if selected in ("codex", "claude"):
                login = "codex login" if selected == "codex" else "claude auth login"
                out.text(f"If needed, sign in with {login}.")
            elif selected != "disabled" and (not values.get(f"backends.{selected}.model") or (
                    selected == "openai_compatible" and not values.get(f"backends.{selected}.base_url"))):
                out.text("Backend setup pending. Set the endpoint and model with git sm config.")
            if selected == "openai_compatible":
                out.text("For authenticated endpoints, supply GIT_SMART_API_KEY in the environment.")
            if values["ui.personality"] == "agent86" and sys.stdout.isatty():
                out.blank()
                out.text("Agent 86 reporting for duty.", role="file")
        return 0
    except (SmartError, OSError, KeyboardInterrupt) as exc:
        reason = (str(exc) if isinstance(exc, SmartError) else "Installation cancelled."
                  if isinstance(exc, KeyboardInterrupt) else "A required installation path is unavailable.")
        print(ui.color("Error: " + reason, 31), file=sys.stderr)
        return 1


def verify_launcher(source):
    result = subprocess.run([source, "--help"], stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    return result.returncode == 0


def doctor(argv):
    parser = argparse.ArgumentParser(prog="git smart doctor", description="Inspect local backend setup.")
    parser.parse_args(argv)
    out = ui.Display()
    try:
        config = read_config()
        name = effective(config, "smart.backend")[0] or persistent(config, "general.backend")[0]
        out.heading("Git Smart diagnostics")
        show_checks(out, detected(config))
        out.text("Git aliases: " + ("Registered" if all(
            alias_entries(key) == [alias_value(action)] for key, action in ALIASES.items()) else "Incomplete"))
        out.heading("Configuration", blank=True)
        out.text(f"Selected backend: {BACKEND_LABELS[name]}")
        if name == "disabled":
            out.text("No AI inference requests were made.")
            return 0
        model = persistent(config, "smart.model")[0] or persistent(config, f"backends.{name}.model")[0]
        out.text("Model: " + ("Configured" if model else "CLI default" if name in ("codex", "claude") else "Missing"))
        if name in ("ollama", "openai_compatible"):
            url = persistent(config, f"backends.{name}.base_url")[0]
            out.text("Endpoint: " + ("Configured; connectivity not checked" if url else "Missing"))
        out.text("Reasoning effort: configured per operation or inherited from the backend")
        out.text(f"Personality: {effective(config, 'ui.personality')[0]}")
        out.blank()
        out.text("No AI inference requests were made.")
        return 0
    except (SmartError, OSError) as exc:
        print(f"Error: {exc if isinstance(exc, SmartError) else 'Could not inspect the local setup.'}", file=sys.stderr)
        return 1
