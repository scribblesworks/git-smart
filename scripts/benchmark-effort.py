#!/usr/bin/env python3
"""Opt-in comparison against temporary, reproducible Git changes."""

import argparse
import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
RELATED = {"worker/worker.py", "worker/README.md", "tests/test_worker.py"}


def write(repo, path, text):
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)


def fixture(repo, env):
    git = ["git", "-C", str(repo)]
    subprocess.run([*git, "init", "-q"], env=env, check=True)
    layout = ("version: 1\n" + "\n".join(f"# fixed line {i}" for i in range(12))
              + "\nruntime: old\n")
    write(repo, "media/compose.yaml", layout)
    subprocess.run([*git, "add", "."], env=env, check=True)
    subprocess.run([*git, "-c", "user.name=Benchmark", "-c", "user.email=benchmark@example.invalid",
                    "commit", "-qm", "Fixture baseline", "--no-gpg-sign"], env=env, check=True)
    write(repo, "media/compose.yaml", layout.replace("version: 1", "version: 2").replace(
        "runtime: old", "runtime: host-mount"))
    write(repo, "worker/worker.py", "def queue_disc(disc):\n    return {'pending': disc}\n")
    write(repo, "worker/README.md", "Use queue_disc() to send a disc to the media queue.\n")
    write(repo, "tests/test_worker.py", "def test_queue():\n    assert queue_disc('disc') == {'pending': 'disc'}\n")
    write(repo, "inference/compose.yaml", "services:\n  inference:\n    image: fixture-inference\n")
    write(repo, "gateway/compose.yaml", "services:\n  gateway:\n    environment:\n      UPSTREAM_URL: http://inference:11434\n")
    write(repo, "runtime/machine-state.json", '{"generated": true, "machine": "fixture"}\n')
    write(repo, "media/.env.example", "# Environment template\n")
    write(repo, "private/local.txt", "Not included in the benchmark request.\n")


def main():
    parser = argparse.ArgumentParser(description="Compare AI effort settings on a temporary repository.")
    parser.add_argument("--live", action="store_true", help="authorize real backend usage")
    parser.add_argument("efforts", nargs="*", default=["low", "medium", "high"])
    args = parser.parse_args()
    if not args.live:
        parser.error("--live is required because the benchmark consumes AI usage")
    if any(level not in ("auto", "none", "minimal", "low", "medium", "high", "xhigh", "inherit")
           for level in args.efforts):
        parser.error("unknown reasoning effort")
    env = {key: value for key, value in os.environ.items() if key not in (
        "GIT_DIR", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_PREFIX", "GIT_WORK_TREE",
        "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT",
    )}
    env.update(GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
    with TemporaryDirectory(prefix="git-smart-benchmark-") as directory:
        repo = Path(directory)
        fixture(repo, env)
        for level in args.efforts:
            result = subprocess.run([ROOT / "bin/git-smart-batch", "--dry-run", "--no-push", "--json",
                                     "--exclude", "private", "--effort", level], cwd=repo, env=env,
                                    capture_output=True, text=True)
            response = json.loads(result.stdout)
            grouping = [{change["path"] for change in group["changes"]} for group in response.get("groups", ())]
            assigned = sum(len(group["units"]) for group in response.get("groups", ()))
            ungrouped = len(response.get("ungrouped", ()))
            print(json.dumps({
                "effort": level, "valid_plan": result.returncode == 0,
                "repair_attempts": response.get("repair_attempts"),
                "assigned_units": assigned if result.returncode == 0 else None,
                "ungrouped_units": ungrouped if result.returncode == 0 else None,
                "related_worker_files_together": any(RELATED <= paths for paths in grouping) if grouping else None,
                "usage": response.get("ai_usage", []),
            }), flush=True)


if __name__ == "__main__":
    main()
