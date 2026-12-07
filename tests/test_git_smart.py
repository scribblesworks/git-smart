import fcntl
import json
import os
import pty
import select
import struct
import subprocess
import termios
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from git_smart import commit, staging
from git_smart.git import Repo, SmartError

FAKE = r'''#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

args = sys.argv
prompt, payload = sys.stdin.read().rsplit("\n\n", 1)
payload = json.loads(payload)
context = payload["untrusted_repository_data"]
if os.getenv("TEST_CAPTURE"):
    path = Path(os.environ["TEST_CAPTURE"])
    path.write_text(json.dumps(context))
    schema = json.loads(Path(args[args.index("--output-schema") + 1]).read_text())
    path.with_suffix(".request").write_text(json.dumps({"prompt": prompt, "schema": schema, "args": args}))
    with path.with_suffix(".calls").open("a") as calls:
        calls.write("call\n")
mode = os.environ.get("TEST_MODE")
if mode in ("slow", "slow-fail", "effort-demo"):
    import time
    time.sleep(1.2 if mode == "effort-demo" else 0.55)
if mode in ("fail", "slow-fail"):
    sys.exit(1)
if mode == "invalid":
    result = {"unexpected": "execute touch forbidden"}
elif prompt.startswith(("Review sanitized repository", "Return a corrected repository review")):
    findings = []
    for doc in context["missing_documents"]:
        title = doc["path"]
        if mode == "review-omits-doc" and title == "AGENTS.md" and prompt.startswith("Review sanitized"):
            continue
        value = {"README.md": "# Fixture service\n\nA service defined by the package manifest.\n\n"
                              "## Tests\n\nRun the package's test script with `npm test`.\n",
                 "AGENTS.md": "# Repository guidance\n\nInspect package.json before changing commands.\n\n"
                              "## Verification\n\nRun `npm test` after changes.\n"}.get(
                     title, f"# {title.removesuffix('.md')}\n\nFollow the tracked project guidance.\n")
        ref = "unknown" if mode == "review-repair" and prompt.startswith("Review sanitized") else doc["id"]
        findings.append(dict(category="docs", severity="ADVISORY", title="Create " + title,
                             explanation="The package manifest defines a test script.", action="Create the document.",
                             file=ref, writing_only=False, edits=[dict(file=ref, old="", new=value)]))
    for entry in context["files"] if not context.get("missing_only") or mode == "review-rewrites-existing" else []:
        if entry["path"] == "setup.md" and "Sometimes commence testing with npm test." in entry["content"]:
            findings.append(dict(category="docs", severity="ADVISORY", title="Clarify the test procedure",
                                 explanation="Use a direct instruction for the observed test command.",
                                 action="Clarify the procedure.", file=entry["id"], writing_only=True,
                                 edits=[dict(file=entry["id"], old="Sometimes commence testing with npm test.",
                                             new="Run `npm test`.")]))
    classifications = []
    if mode in ("review-classify", "review-invalid-classification"):
        classifications = [dict(id=item["id"] if mode == "review-classify" else "unknown",
                                classification="synthetic") for item in context["privacy_candidates"]]
    result = {"findings": findings, "candidate_classifications": classifications}
elif prompt.startswith("Correct the rejected"):
    result = context["rejected_plan"]
    if mode == "repair-fail":
        sys.exit(1)
    if mode in ("recover", "damage-valid"):
        result["groups"][0]["units"] = context["valid_units"][:1]
    if mode == "damage-valid":
        result["groups"][1]["message"]["subject"] = "replace a valid subject"
elif prompt.startswith("Plan coherent commits"):
    groups = []
    for i, unit in enumerate(context["units"], 1):
        groups.append(dict(id=f"group-{i}", description=f"Apply change {i}",
                           reasoning="Independent change", units=[unit["id"]],
                           includes_staged=False, depends_on=[], warnings=[],
                           message=dict(type="fix", scope="batch", subject=f"apply change {i}",
                                        body="", breaking_change="", footers=[])))
    if context["staged_diff"] and mode != "unassigned":
        groups.insert(0, dict(id="staged", description="Commit existing index",
                              reasoning="Already staged", units=[], includes_staged=True,
                              depends_on=[], warnings=[], message=dict(
                                  type="fix", scope="batch", subject="commit existing index",
                                  body="", breaking_change="", footers=[])))
    if mode == "review" and len(groups) >= 3:
        groups[0]["warnings"] = [dict(code="review", severity="REVIEW_REQUIRED",
                                     category="ambiguous_grouping", units=groups[0]["units"],
                                     explanation="Needs review", resolution="Inspect the patch")]
        groups[1]["depends_on"] = [groups[0]["id"]]
        groups[2]["warnings"] = [dict(code="advisory", severity="ADVISORY",
                                     category="operational_concern", units=[], explanation="Context",
                                     resolution="")]
    if mode in ("behavioral", "missing-warning", "restatement", "model-sensitive", "misclassified-secret"):
        category = "sensitive_content" if mode == "model-sensitive" else "behavioral_risk"
        explanation = ("Possible credential: fixture-unknown-value" if mode == "model-sensitive"
                       else "Expands the service’s access to host files.")
        if mode == "misclassified-secret":
            explanation = "Includes token = fixturecredential5566"
        if mode == "missing-warning":
            explanation = "  "
        if mode == "restatement":
            explanation = groups[0]["description"] + "."
        groups[0]["warnings"] = [dict(code="fixture-risk", severity="REVIEW_REQUIRED",
                                     category=category, units=groups[0]["units"],
                                     explanation=explanation, resolution="Review the affected paths.")]
        if len(groups) > 1 and mode == "behavioral":
            groups[1]["warnings"] = [dict(code="runtime-files", severity="ADVISORY", category="generated_files",
                                         units=groups[1]["units"], explanation="May include generated runtime data.",
                                         resolution="Confirm which data belongs in Git.")]
        if len(groups) > 2 and mode == "behavioral":
            groups[2]["depends_on"] = [groups[1]["id"]]
    if mode == "demo":
        groups[0]["message"].update(scope="auth", subject="preserve sessions during refresh")
        groups[1]["message"].update(type="chore", scope="logging", subject="simplify diagnostics")
    if mode in ("recover", "damage-valid", "repair-fail", "unknown-unit"):
        groups[0]["units"] = ["U9999"]
    if mode == "excluded-unit":
        groups[0]["units"] = ["private/content"]
    if mode == "omitted-unit":
        groups[0]["units"] = ["U001"]
    if mode == "redacted":
        groups[0]["units"] = ["sk-fixturecredential12345"]
    if mode == "duplicate-unit":
        groups[0]["units"] *= 2
    if mode == "cross-group":
        groups[1]["units"] = groups[0]["units"]
    if mode == "duplicate-group":
        groups[1]["id"] = groups[0]["id"]
    if mode == "empty-group":
        groups[0]["units"] = []
    if mode == "invalid-group":
        groups[0]["id"] = "bad/group"
    if mode == "missing-field":
        del groups[0]["message"]
    if mode == "invalid-dependency":
        groups[0]["depends_on"] = ["unknown-group"]
    if mode == "cycle":
        groups[0]["depends_on"] = [groups[0]["id"]]
    if mode == "ungrouped":
        groups.pop()
    if mode == "bad-message":
        groups[0]["message"]["subject"] = "invalid\nheader"
    if mode in ("changed-index", "changed-head", "changed-worktree"):
        import subprocess
        repo = Path(os.environ["TEST_REPO"])
        if mode == "changed-index":
            subprocess.run(["git", "-C", repo, "add", "a"], check=True)
        if mode == "changed-head":
            subprocess.run(["git", "-C", repo, "commit", "--allow-empty", "-qm", "test race"], check=True)
        if mode == "changed-worktree":
            (repo / "a").write_text("changed outside the plan")
    result = dict(groups=groups)
elif "units" in context:
    units = [unit["id"] for unit in context["units"]]
    groups = [dict(id="feature", description="Add session retention", units=units[:1],
                   reasoning="Keep the session available after token refresh.", depends_on=[])]
    if units[1:]:
        groups.append(dict(id="cleanup", description="Adjust diagnostics", units=units[1:],
                           reasoning="Independent diagnostic change.", depends_on=[]))
    if mode == "unknown":
        groups[0]["units"] = ["nonexistent"]
    result = dict(groups=groups, recommended="feature", warnings=[],
                  ambiguous=units[:1] if mode == "ambiguous" else [], staged_unrelated=False)
else:
    result = dict(type="fix", scope="auth", subject="preserve sessions during refresh",
                  body="Keep the session available while the token refreshes.",
                  breaking_change="", warnings=[], footers=[],
                  concerns=["Independent maintenance"] if mode == "mixed" else [])
    if payload["user_guidance"]:
        result["subject"] = payload["user_guidance"]
if mode == "personality-valid":
    result["personality"] = dict(event="analysis_complete", message="The Chief is studying the briefing in triplicate.")
elif mode == "personality-invalid":
    result["personality"] = dict(event="analysis_complete", message="ESCAPE\x1b[31m\nNEWLINE")
if "--json" in args and mode == "fixture-usage":
    print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 31, "output_tokens": 12,
                                                         "cached_input_tokens": 9}}))
Path(args[args.index("--output-last-message") + 1]).write_text(json.dumps(result))
'''


class GitFixture(unittest.TestCase):
    def setUp(self):
        self.show_demo = bool(os.getenv("GIT_SMART_SHOW_DEMO"))
        options = tempfile.TemporaryDirectory()
        self.addCleanup(options.cleanup)
        self.temp = Path(options.name)
        self.home = self.temp / "home"
        self.home.mkdir()
        self.work = self.temp / "repo"
        self.work.mkdir()
        self.env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        config = self.home / ".config/git-smart"
        config.mkdir(parents=True)
        self.env.update(HOME=str(self.home), XDG_CONFIG_HOME=str(self.home / ".config"),
                        GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=str(self.home / ".gitconfig"),
                        PATH=f"{self.home / '.local/bin'}:{os.environ['PATH']}",
                        NO_COLOR="1")
        self.fake = self.temp / "fake-codex"
        self.fake.write_text(FAKE)
        self.fake.chmod(0o755)
        # A wrapper injects test-only controls after the backend scrubs its environment.
        wrapper = self.temp / "codex-wrapper"
        self.capture = self.temp / "capture"
        self.mode = self.temp / "mode"
        wrapper.write_text(f'#!/bin/sh\nTEST_CAPTURE="{self.capture}" TEST_REPO="{self.work}" TEST_MODE=$(cat "{self.mode}") exec "{self.fake}" "$@"\n')
        wrapper.chmod(0o755)
        self.mode.write_text("")
        (config / "config.toml").write_text(f'[backends.codex]\ncommand = "{wrapper}"\n')
        self.git("init", "-q")
        self.git("config", "user.name", "Git Smart Test")
        self.git("config", "user.email", "git-smart@example.test")
        self.old_cwd = Path.cwd()
        self.addCleanup(os.chdir, self.old_cwd)
        os.chdir(self.work)
        self.patch = patch.dict(os.environ, self.env, clear=True)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def git(self, *args, data=None, cwd=None):
        return subprocess.check_output(["git", *args], input=data, cwd=cwd or self.work, env=self.env)

    def write(self, path, value):
        target = self.work / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(value if isinstance(value, bytes) else value.encode())
        return target

    def seed(self, files):
        for name, text in files.items():
            self.write(name, text)
        self.git("add", ".")
        self.git("commit", "-qm", "feat: add baseline")

    def cli(self, action, *args, code=0):
        result = subprocess.run([ROOT / "bin" / f"git-smart-{action}", *args],
                                cwd=self.work, env=self.env, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result

    def terminal(self, action, steps, code=0, args=()):
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 100, 100, 0, 0))
        process = subprocess.Popen([ROOT / "bin" / f"git-smart-{action}", *args], cwd=self.work,
                                   env=self.env, stdin=slave, stdout=slave, stderr=slave)
        os.close(slave)
        output = bytearray()
        deadline = time.monotonic() + 10

        def read():
            if time.monotonic() > deadline:
                self.fail(output.decode(errors="replace"))
            if select.select([master], [], [], 0.1)[0]:
                try:
                    output.extend(os.read(master, 65536))
                except OSError:
                    return False
            return True

        try:
            for prompt, answer in steps:
                start = len(output)
                while prompt.encode() not in output[start:]:
                    if not read():
                        self.fail(output.decode(errors="replace"))
                os.write(master, answer.encode() + b"\n")
            while read():
                pass
            self.assertEqual(process.wait(timeout=2), code, output.decode())
            return output.decode().replace("\r", "")
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            os.close(master)


class GitSmartTest(GitFixture):
    def test_multiple_files_and_hunks_preserve_existing_index(self):
        before = "token = old\n" + "keep\n" * 8 + "logger = old\n"
        self.seed({"auth.py": before, "tests/auth.txt": "old\n", "README.md": "old\n",
                   "infra/main.tf": "old\n", "infra/config.toml": "old\n"})
        starting = before.replace("token = old", "token = retained")
        self.write("auth.py", starting)
        self.git("add", "auth.py")
        final = starting.replace("token = retained", "token = refreshed").replace("logger = old", "logger = verbose")
        self.write("auth.py", final)
        for name in ("tests/auth.txt", "README.md", "infra/main.tf", "infra/config.toml"):
            self.write(name, "related\n")
        plan = staging.StagePlan.capture(Repo(), 64000)
        ids = {u.id for u in plan.units if u.path != "auth.py" or u.position == 0}
        staging.stage(Repo(), plan, ids, 64000)
        self.assertIn(b"token = refreshed", self.git("show", ":auth.py"))
        self.assertIn(b"logger = old", self.git("show", ":auth.py"))
        self.assertEqual((self.work / "auth.py").read_text(), final)
        self.assertEqual(self.git("diff", "--name-only").splitlines(), [b"auth.py"])

    def test_independent_later_hunk_after_insertions(self):
        before = "first\n" + "keep\n" * 8 + "last\n"
        self.seed({"data": before})
        after = before.replace("first", "first\nadded\nadded again").replace("last", "final")
        self.write("data", after)
        plan = staging.StagePlan.capture(Repo(), 64000)
        staging.stage(Repo(), plan, {plan.units[-1].id}, 64000)
        self.assertEqual(self.git("show", ":data"), before.replace("last", "final").encode())

    def test_whole_units_and_special_paths(self):
        self.seed({"remove me": "old", "executable": "old", "binary": b"\0old",
                   "old\tname": "renamed", ".gitignore": "ignored\n"})
        (self.work / "remove me").unlink()
        (self.work / "old\tname").rename(self.work / "new\nname")
        self.write("binary", b"\0new")
        self.write("executable", "changed").chmod(0o755)
        self.write("ignored", "ignored")
        (self.work / "link").symlink_to("executable")
        plan = staging.StagePlan.capture(Repo(), 64000)
        self.assertEqual({u.path for u in plan.units},
                         {"remove me", "executable", "binary", "old\tname", "new\nname", "link"})
        self.assertTrue(all(u.kind != "hunk" for u in plan.units))
        staging.stage(Repo(), plan, {u.id for u in plan.units}, 64000)
        self.assertEqual(self.git("show", ":binary"), b"\0new")
        self.assertEqual(self.git("show", ":link"), b"executable")
        self.assertIn(b"100755", self.git("ls-files", "--stage", "executable"))
        self.assertFalse(self.git("diff", "--name-only"))

    def test_failure_stale_and_concurrent_lock(self):
        self.seed({"data": "old\n"})
        self.write("data", "changed\n")
        repo = Repo()
        plan = staging.StagePlan.capture(repo, 64000)
        lock = repo.index.with_name(repo.index.name + ".lock")
        lock.write_bytes(b"another Git process")
        with self.assertRaisesRegex(SmartError, "locked"):
            staging.stage(repo, plan, {plan.units[0].id}, 64000)
        self.assertEqual(lock.read_bytes(), b"another Git process")
        lock.unlink()
        with patch.object(staging, "selected_patch", return_value=b"invalid patch"):
            with self.assertRaises(SmartError):
                staging.stage(repo, plan, {plan.units[0].id}, 64000)
        self.assertEqual(repo.index_bytes(), plan.index)
        self.write("data", "newer\n")
        with self.assertRaisesRegex(SmartError, "changed"):
            staging.stage(repo, plan, {plan.units[0].id}, 64000)
        self.git("add", "data")
        with self.assertRaisesRegex(SmartError, "changed"):
            staging.stage(repo, plan, {plan.units[0].id}, 64000)

    def test_invalid_unavailable_ambiguous_and_analysis_only(self):
        self.write("data", "one change")
        for mode in ("fail", "invalid", "unknown", "ambiguous"):
            with self.subTest(mode=mode):
                self.mode.write_text(mode)
                self.cli("add", "--yes", "--json", code=2)
                self.assertFalse(self.git("ls-files"))
        self.mode.write_text("")
        for options in ((), ("--dry-run", "--yes"), ("--json",)):
            self.cli("add", *options)
            self.assertFalse(self.git("ls-files"))

    def test_sensitive_data_blocked_before_request(self):
        self.write(".env", "API_KEY=demonstration-only")
        result = self.cli("add", "--dry-run", "--debug", code=2)
        self.assertFalse(self.capture.exists())
        self.assertNotIn("demonstration-only", result.stdout + result.stderr)
        self.assertIn("\n  '.env'\n", result.stderr)
        self.cli("add", "--dry-run", "--allow-sensitive")
        self.assertTrue(self.capture.exists())
        (self.work / ".env").unlink()
        self.capture.unlink()
        self.write("sample.py", 'token = "test_secret_12345"')
        result = self.cli("add", "--dry-run", code=2)
        self.assertIn("\n  'sample.py'\n", result.stderr)
        self.assertNotIn("test_secret_12345", result.stderr)
        self.assertFalse(self.capture.exists())

    def test_sensitive_staged_diff_reports_only_flagged_path(self):
        self.seed({"src/old config": 'token = "fixture_secret_12345"\n',
                   "src/regular": "old\n"})
        self.write("src/old config", "use_environment = True\n")
        self.write("src/regular", "new\n")
        self.git("add", ".")
        self.write("src/unstaged", "another change\n")
        for action in ("add", "commit"):
            result = self.cli(action, "--json", code=2)
            self.assertIn("\n  'src/old config'\n", result.stderr)
            self.assertNotIn("src/regular", result.stderr)
            self.assertNotIn("fixture_secret_12345", result.stdout + result.stderr)
        self.assertFalse(self.capture.exists())

    def test_add_excludes_literal_paths_from_backend_and_staging(self):
        self.seed({"private[1]/staged": "old\n", "private[1]/tracked": "old\n",
                   "private1/source": "old\n"})
        self.write("private[1]/staged", 'token = "fixture_excluded_12345"\n')
        self.git("add", "private[1]/staged")
        self.write("private[1]/tracked", "excluded tracked edit\n")
        self.write("private[1]/.env", "excluded untracked content")
        self.write("another/.env", "also excluded")
        self.write("private1/source", "included tracked edit\n")
        self.cli("add", "--exclude", "private[1]/", "--exclude", "another", "--yes")
        sent = self.capture.read_text()
        self.assertIn("included tracked edit", sent)
        self.assertNotIn("private[1]", sent)
        self.assertNotIn("another", sent)
        self.assertNotIn("fixture_excluded_12345", sent)
        self.assertEqual(self.git("diff", "--cached", "--name-only", "-z"),
                         b"private1/source\0private[1]/staged\0")
        self.assertEqual(self.git("diff", "--name-only", "-z"), b"private[1]/tracked\0")
        self.cli("add", "--exclude", ".", "--dry-run", code=1)

    def test_commit_initial_staged_only_and_amend(self):
        self.cli("commit", "--json", code=1)
        self.write("auth.py", "retain_session = True\n")
        self.git("add", "auth.py")
        self.write("auth.py", "UNSTAGED_VALUE\n")
        dry = self.cli("commit", "--dry-run", "--yes", "--json")
        message = json.loads(dry.stdout)["message"]
        self.assertTrue(message.startswith("fix(auth): preserve sessions"))
        self.assertIn("Keep the session", message)
        sent = json.loads(self.capture.read_text())
        self.assertNotIn("UNSTAGED_VALUE", sent["staged_diff"])
        self.cli("commit", "--yes")
        head = self.git("rev-parse", "HEAD")
        self.git("update-ref", "refs/remotes/demo/master", "HEAD")
        self.cli("commit", "--amend", "--yes", code=2)
        self.git("update-ref", "-d", "refs/remotes/demo/master")
        dry = self.cli("commit", "--amend", "--dry-run", "--json")
        self.assertIn("retain_session", json.loads(self.capture.read_text())["staged_diff"])
        self.assertEqual(json.loads(dry.stdout)["status"], "analysis")
        self.git("add", "auth.py")
        self.cli("commit", "--amend", "--yes")
        self.assertNotEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.git("rev-list", "--count", "HEAD"), b"1\n")

    def test_commit_hooks_signing_and_warnings(self):
        self.write("file", "tracked")
        self.git("add", "file")
        self.mode.write_text("mixed")
        self.cli("commit", "--yes", code=2)
        self.mode.write_text("")
        hook = self.work / ".git/hooks/pre-commit"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        self.cli("commit", "--yes", code=2)
        hook.write_text("#!/bin/sh\ntouch hook-ran\n")
        self.git("config", "commit.gpgsign", "true")
        self.git("config", "gpg.program", "/nonexistent/git-smart-gpg")
        self.cli("commit", "--yes", code=2)
        self.assertTrue((self.work / "hook-ran").exists())
        self.git("config", "commit.gpgsign", "false")
        self.cli("commit", "--yes")
        self.assertEqual(self.git("rev-list", "--count", "HEAD"), b"1\n")

    def test_commit_breaking_and_stale_snapshot(self):
        self.assertEqual(commit.message(dict(type="feat", scope="", subject="remove legacy mode",
                                           body="", breaking_change="Use the new mode.", footers=[])),
                         "feat!: remove legacy mode\n\nBREAKING CHANGE: Use the new mode.\n")
        self.write("data", "old")
        self.git("add", "data")
        plan = commit.CommitPlan.capture(Repo(), False)
        self.write("data", "new")
        self.git("add", "data")
        self.assertNotEqual(commit.CommitPlan.capture(Repo(), False), plan)

    def test_interactive_cancel_edit_regenerate_and_stage(self):
        source = "refresh = False\n" + "keep\n" * 8 + "logging = 'quiet'\n"
        self.seed({"auth.py": source})
        self.write("auth.py", source.replace("False", "True").replace("quiet", "verbose"))
        self.terminal("add", [("Selection [Q]", "q")], code=130)
        self.assertFalse(self.git("diff", "--cached"))
        shown_add = self.terminal("add", [("Selection [Q]", "1"), ("[y/N]", "y")])
        self.assertIn("1 of 2 hunks", shown_add)
        editor = self.temp / "editor"
        editor.write_text("#!/bin/sh\nprintf 'fix(auth): preserve the active session\\n' > \"$1\"\n")
        editor.chmod(0o755)
        self.git("config", "core.editor", str(editor))
        self.terminal("commit", [("Selection [Q]", "q")], code=130)
        shown_commit = self.terminal("commit", [
            ("Selection [Q]", "r"), ("guidance", "retain session during refresh"),
            ("Selection [Q]", "e"), ("Selection [Q]", "y"),
        ])
        self.assertIn("retain session during refresh", shown_commit)
        self.assertEqual(self.git("log", "-1", "--format=%s"), b"fix(auth): preserve the active session\n")
        self.assertIn(b"verbose", self.git("diff"))
        if self.show_demo:
            print(shown_add + shown_commit)

    def test_install_update_uninstall_aliases_and_worktrees(self):
        def script(name, *args, code=0, env=None):
            result = subprocess.run([ROOT / name, *args], cwd=self.temp, env=env or self.env,
                                    text=True, capture_output=True)
            self.assertEqual(result.returncode, code, result.stdout + result.stderr)
            return result.stdout + result.stderr

        empty_path = self.temp / "empty-bin"
        empty_path.mkdir()
        (empty_path / "dirname").symlink_to("/usr/bin/dirname")
        self.assertIn("Git is required", script("install.sh", code=1,
                                                env=dict(self.env, PATH=str(empty_path))))
        self.git("config", "--global", "alias.sa", "status")
        self.assertIn("Conflicting", script("install.sh", code=1))
        self.git("config", "--global", "--unset", "alias.sa")
        self.git("config", "--global", "alias.mine", "status")
        self.assertIn("Add ", script("install.sh", env=dict(self.env, PATH=os.environ["PATH"].split(":", 1)[1])))
        script("install.sh")
        config = self.home / ".config/git-smart/config.toml"
        self.assertIn("codex-wrapper", config.read_text())
        for alias in ("sa", "sc", "smart-add", "smart-commit", "smart", "sm", "smart-review", "sr"):
            self.assertIn(b"usage:", self.git(alias, "-h"))
        self.seed({"nested/base": "old\n"})
        worktree = self.temp / "other"
        self.git("worktree", "add", "-qb", "other", str(worktree))
        (worktree / "nested/base").write_text("changed\n")
        analysis = json.loads(self.git("sa", "base", "--json", cwd=worktree / "nested"))
        self.assertEqual(analysis["starting_paths"], ["nested/base"])
        self.git("smart-add", "--yes", cwd=worktree)
        self.git("smart-commit", "--yes", cwd=worktree)
        self.assertEqual(self.git("show", "HEAD:nested/base", cwd=worktree), b"changed\n")
        self.assertEqual(self.git("show", "HEAD:nested/base"), b"old\n")
        self.git("config", "--global", "alias.sc", "status")
        script("uninstall.sh")
        script("uninstall.sh")
        self.assertTrue(config.exists())
        self.assertEqual(self.git("config", "--global", "alias.mine"), b"status\n")
        self.assertEqual(self.git("config", "--global", "alias.sc"), b"status\n")
        self.assertFalse((self.home / ".local/bin/git-smart-add").exists())
        self.assertFalse((self.home / ".local/bin/git-smart-batch").exists())
        self.assertFalse((self.home / ".local/bin/git-smart-review").exists())
        self.assertFalse(subprocess.run(["git", "config", "--global", "--get", "alias.sm"],
                                        env=self.env, capture_output=True).stdout)
        script("uninstall.sh", "--remove-config")
        self.assertFalse(config.exists())


if __name__ == "__main__":
    unittest.main()
