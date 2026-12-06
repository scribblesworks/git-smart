"""Run Codex in a separate analysis directory."""

import json
import os
import signal
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from ..git import SmartError
from .base import RequestBackend


class Codex(RequestBackend):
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
                "--color", "never", "--output-schema", str(schema_path),
                "--output-last-message", str(output),
            ]
            if self.options.get("model"):
                args.extend(["--model", self.options["model"]])
            env = {key: value for key, value in os.environ.items() if key in {
                "PATH", "HOME", "CODEX_HOME", "USER", "LANG", "LC_ALL",
                "OPENAI_API_KEY", "SSL_CERT_FILE", "SSL_CERT_DIR",
            }}
            with subprocess.Popen(
                [*args, "-"], cwd=work, env=env, stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True,
            ) as process:
                try:
                    process.communicate(prompt.encode(), timeout=self.timeout)
                except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
                    if isinstance(exc, KeyboardInterrupt):
                        raise
                    raise TimeoutError from exc
                if process.returncode or not output.is_file():
                    raise SmartError("Codex analysis failed. Check CLI compatibility and authentication.")
            return json.loads(output.read_bytes())
