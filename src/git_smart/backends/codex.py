"""Run Codex in a separate analysis directory."""

import json
import os
import signal
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from ..effort import LEVELS, Reasoning
from ..git import SmartError
from .base import RequestBackend


class Codex(RequestBackend):
    def reasoning(self, requested):
        model = self.options.get("model", "")
        supported = None
        if model in ("gpt-5.6", "gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna"):
            supported = tuple(level for level in LEVELS if level != "minimal")
        elif model in ("gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.1-sol"):
            supported = ("low", "medium", "high", "xhigh")
        if requested in ("auto", "inherit"):
            return Reasoning(requested, supported=supported)
        if (supported is not None and requested not in supported) or (supported is None and requested == "none"):
            return Reasoning(requested, status="unsupported" if supported else "unknown", supported=supported)
        return Reasoning(requested, "model_reasoning_effort", requested, "requested", supported)

    def request(self, prompt, schema):
        with TemporaryDirectory(prefix="git-smart-codex-", dir="/tmp") as directory:
            work = Path(directory)
            schema_path = work / "schema.json"
            output = work / "result.json"
            schema_path.write_text(json.dumps(schema))
            args = [
                self.options.get("command", "codex"), "exec",
                "--sandbox", "read-only", "--skip-git-repo-check",
                "--ignore-user-config", "--ignore-rules", "--ephemeral",
                "--disable", "shell_tool", "--disable", "unified_exec",
                "--disable", "plugins",
                "-c", 'approval_policy="never"', "-c", "project_doc_max_bytes=0",
                "-c", 'shell_environment_policy.inherit="none"',
                "--color", "never", "--json", "--output-schema", str(schema_path),
                "--output-last-message", str(output),
            ]
            requested = self.reasoning(self.options.get("resolved_effort", "auto"))
            if requested.parameter:
                args.extend(["-c", f"{requested.parameter}={json.dumps(requested.value)}"])
            if self.options.get("model"):
                args.extend(["--model", self.options["model"]])
            env = {key: value for key, value in os.environ.items() if key in {
                "PATH", "HOME", "CODEX_HOME", "USER", "LANG", "LC_ALL",
                "OPENAI_API_KEY", "SSL_CERT_FILE", "SSL_CERT_DIR",
            }}
            with subprocess.Popen(
                [*args, "-"], cwd=work, env=env, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                start_new_session=True,
            ) as process:
                try:
                    events, _ = process.communicate(prompt.encode(), timeout=self.timeout)
                except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
                    if isinstance(exc, KeyboardInterrupt):
                        raise
                    raise TimeoutError from exc
                if process.returncode or not output.is_file():
                    hint = (f" Check compatibility with requested effort {requested.requested}."
                            if requested.parameter else "")
                    raise SmartError("Codex analysis failed. Check CLI compatibility and authentication." + hint)
            for line in events.splitlines():
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict) and event.get("type") == "turn.completed":
                    usage = event.get("usage")
                    if isinstance(usage, dict):
                        self.usage(**{key: usage.get(key) for key in (
                            "input_tokens", "output_tokens", "cached_input_tokens", "reasoning_tokens",
                        )})
            return json.loads(output.read_bytes())
