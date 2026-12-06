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
