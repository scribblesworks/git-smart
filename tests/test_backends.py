import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from git_smart.backends.openai_compatible import NoRedirect, OpenAICompatible
from git_smart.git import SmartError


class CompatibleBackendTest(unittest.TestCase):
    def test_structured_request_and_response(self):
        options = {"base_url": "http://localhost:11434/v1", "model": "fixture",
                   "api_key_env": "GIT_SMART_TEST_KEY"}
        opener = Mock()
        assistant = {"warnings": []}
        opener.open.return_value = io.BytesIO(json.dumps({
            "choices": [{"message": {"content": json.dumps(assistant)}}],
        }).encode())
        with patch.dict(os.environ, {"GIT_SMART_TEST_KEY": "mock-only"}), patch(
            "git_smart.backends.openai_compatible.build_opener", return_value=opener
        ) as build:
            self.assertEqual(OpenAICompatible(options).analyze("Git context", {}), assistant)
        self.assertIsInstance(build.call_args.args[0], NoRedirect)
        request = opener.open.call_args.args[0]
        self.assertEqual(request.full_url, "http://localhost:11434/v1/chat/completions")
        self.assertEqual(request.get_header("Authorization"), "Bearer mock-only")
        self.assertEqual(json.loads(request.data)["response_format"]["type"], "json_schema")

    def test_backend_retries_without_provider_fallback(self):
        with patch("git_smart.backends.openai_compatible.build_opener") as build, patch(
            "git_smart.backends.base.time.sleep"
        ):
            build.return_value.open.side_effect = TimeoutError
            retries = Mock()
            with self.assertRaisesRegex(SmartError, "timed out"):
                OpenAICompatible({"base_url": "https://example.test/v1", "model": "fixture",
                                  "retries": 1}).analyze("Git context", {}, on_retry=retries)
            self.assertEqual(build.return_value.open.call_count, 2)
            retries.assert_called_once_with(1, 1)


class ClaudeBackendTest(unittest.TestCase):
    def fixture(self, directory):
        from git_smart.backends.claude import RESTRICTIONS

        command = Path(directory, "claude")
        command.write_text("""#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
parent = Path(__file__).parent
args = sys.argv[1:]
with (parent / 'calls').open('a') as log:
    log.write(json.dumps([args, os.getcwd(), 'GIT_DIR' in os.environ]) + '\\n')
if args == ['--help']:
    print(""" + repr(" ".join([*RESTRICTIONS, "--json-schema", "--effort"])) + """)
elif args == ['auth', 'status']:
    print((parent / 'login').read_text())
else:
    data = sys.stdin.read()
    if data == 'timeout':
        time.sleep(10)
    print((parent / 'result').read_text())
""")
        command.chmod(0o700)
        (command.parent / "login").write_text(json.dumps({
            "loggedIn": True, "authMethod": "claude.ai", "subscriptionType": "max",
        }))
        (command.parent / "result").write_text(json.dumps({
            "type": "result", "subtype": "success", "is_error": False,
            "structured_output": {"groups": []},
            "usage": {"input_tokens": 42, "cache_read_input_tokens": 10},
        }))
        return command

    def test_restricted_structured_request_and_reasoning(self):
        from tempfile import TemporaryDirectory
        from git_smart.backends.claude import Claude

        with TemporaryDirectory() as directory:
            command = self.fixture(directory)
            provider = Claude({"command": str(command), "resolved_effort": "low", "model": "sonnet"})
            with patch.dict(os.environ, {"GIT_DIR": "/untrusted"}):
                self.assertEqual(provider.analyze("Git context", {"type": "object"}), {"groups": []})
            help_call, auth_call, request = [json.loads(line) for line in
                                            command.with_name("calls").read_text().splitlines()]
            args, work, git_env = request
            self.assertEqual(help_call[0], ["--help"])
            self.assertEqual(auth_call[0], ["auth", "status"])
            self.assertFalse(git_env)
            self.assertTrue(work.startswith("/tmp/git-smart-claude-"))
            for key, value in (("--effort", "low"), ("--tools", ""), ("--setting-sources", ""),
                               ("--disallowedTools", "mcp__*"), ("--permission-mode", "dontAsk"),
                               ("--model", "sonnet")):
                self.assertEqual(args[args.index(key) + 1], value)
            self.assertIn("--strict-mcp-config", args)
            self.assertIn("--no-session-persistence", args)
            self.assertNotIn("--dangerously-skip-permissions", args)
            self.assertEqual(provider.metrics, {"requests": 1, "input_tokens": 42, "cached_input_tokens": 10})
            self.assertEqual(provider.reasoning("minimal").status, "unsupported")

    def test_invalid_response_timeout_and_managed_login(self):
        from tempfile import TemporaryDirectory
        from git_smart.backends.claude import Claude

        with TemporaryDirectory() as directory:
            command = self.fixture(directory)
            opts = {"command": str(command), "timeout": 0.25}
            provider = Claude(opts)
            with self.assertRaisesRegex(SmartError, "timed out"):
                provider.analyze("timeout", {})
            command.with_name("result").write_text('{"type":"result","subtype":"success","result":"private"}')
            with self.assertRaisesRegex(SmartError, "^AI backend returned an invalid response"):
                provider.analyze("Git context", {})
            command.with_name("login").write_text('{"loggedIn":true,"authMethod":"claude.ai","subscriptionType":"team"}')
            with self.assertRaisesRegex(SmartError, "Managed accounts"):
                Claude(opts).analyze("Git context", {})
            command.write_text("#!/bin/sh\necho --print\n")
            with self.assertRaisesRegex(SmartError, "lacks restricted print mode"):
                Claude(opts).analyze("Git context", {})

    def test_cancel_terminates_subprocess_group(self):
        import signal
        from git_smart.backends.claude import Claude

        process = Mock(pid=123)
        process.communicate.side_effect = KeyboardInterrupt
        with patch("git_smart.backends.claude.subprocess.Popen") as popen, patch(
            "git_smart.backends.claude.os.killpg"
        ) as kill:
            popen.return_value.__enter__.return_value = process
            with self.assertRaises(KeyboardInterrupt):
                Claude({}).invoke(["--print"], "/tmp", b"fixture", 1)
            kill.assert_called_once_with(123, signal.SIGKILL)
            process.wait.assert_called_once()


class BackendSwitchTest(unittest.TestCase):
    def test_model_and_effort_options_stay_with_their_backend(self):
        from argparse import Namespace
        from git_smart.backends import backend
        from git_smart.config import reasoning, settings

        config = {
            "general": {"backend": "claude"},
            "smart_commit": {"backend": "ollama"},
            "backends": {"claude": {"model": "sonnet"},
                         "ollama": {"model": "local-fixture", "reasoning_profiles": ["local-fixture=think:none"]}},
        }
        with patch.dict(os.environ, {}, clear=True):
            name, options, _, _ = settings("commit", Namespace(backend=None, model=None), config)
            self.assertEqual(name, "ollama")
            self.assertEqual(options["base_url"], "http://127.0.0.1:11434/v1")
            self.assertEqual(options["response_format"], "json_object")
            self.assertEqual(backend(name, options).reasoning("none").value, False)
            args = Namespace(backend="claude", model=None, effort=None)
            name, options, _, _ = settings("commit", args, config)
            self.assertEqual((name, options["model"]), ("claude", "sonnet"))
            self.assertNotIn("reasoning_profiles", options)
            self.assertEqual(reasoning(config, name, "commit", args), ("low", False))
