import io
import json
from unittest.mock import patch

import test_git_smart
from git_smart.backends.codex import Codex
from git_smart.backends.openai_compatible import OpenAICompatible


class ReasoningBackendTest(test_git_smart.GitFixture):
    def request(self):
        return json.loads(self.capture.with_suffix(".request").read_text())

    def run_add(self, *args):
        self.write("fixture", "data\n")
        return json.loads(self.cli("add", "--json", *args).stdout)

    def test_codex_arguments_usage_sandbox_and_no_config_edit(self):
        home = self.temp / "codex"
        home.mkdir()
        config = home / "config.toml"
        original = 'model_reasoning_effort = "xhigh"\n'
        config.write_text(original)
        self.env["CODEX_HOME"] = str(home)
        self.mode.write_text("fixture-usage")
        result = self.run_add("--effort", "low")
        args = self.request()["args"]
        self.assertIn('model_reasoning_effort="low"', args)
        self.assertEqual(args[args.index("--sandbox") + 1], "read-only")
        for key in ("--ignore-user-config", "--output-schema", "--json", "--ephemeral"):
            self.assertIn(key, args)
        usage = result["ai_usage"][0]
        self.assertEqual(usage["requested_effort"], "low")
        self.assertEqual(usage["reasoning_status"], "requested")
        self.assertEqual(usage["input_tokens"], 31)
        self.assertEqual(usage["cached_input_tokens"], 9)
        self.assertNotIn("effective_effort", usage)
        self.assertNotIn("reasoning_tokens", usage)
        self.assertEqual(config.read_text(), original)
        self.assertEqual(self.capture.with_suffix(".calls").read_text(), "call\n")

    def test_resolution_and_reset(self):
        self.assertEqual(self.run_add()["ai_usage"][0]["requested_effort"], "medium")
        self.cli("batch", "config", "set", "backends.codex.reasoning_effort", "high")
        self.assertEqual(self.run_add()["ai_usage"][0]["requested_effort"], "high")
        self.cli("batch", "config", "set", "smart_add.reasoning_effort", "low")
        self.assertEqual(self.run_add()["ai_usage"][0]["requested_effort"], "low")
        self.env["GIT_SMART_ADD_EFFORT"] = "xhigh"
        self.assertEqual(self.run_add()["ai_usage"][0]["requested_effort"], "xhigh")
        self.assertEqual(self.run_add("--effort", "minimal")["ai_usage"][0]["requested_effort"], "minimal")
        del self.env["GIT_SMART_ADD_EFFORT"]
        self.cli("batch", "config", "set", "smart_add.reasoning_effort", "inherit")
        self.assertEqual(self.run_add()["ai_usage"][0]["requested_effort"], "high")
        self.cli("batch", "config", "reset", "smart_add.reasoning_effort")
        self.cli("batch", "config", "reset", "backends.codex.reasoning_effort")
        self.assertEqual(self.run_add()["ai_usage"][0]["requested_effort"], "medium")
        self.cli("add", "--effort", "invalid", code=2)

    def test_default_commit_and_batch_repair_are_separate(self):
        self.write("fixture", "data\n")
        self.git("add", "fixture")
        result = json.loads(self.cli("commit", "--json").stdout)
        self.assertEqual(result["ai_usage"][0]["requested_effort"], "low")
        self.git("rm", "--cached", "fixture")
        self.mode.write_text("recover")
        data = json.loads(self.cli("batch", "--json", "--effort", "high").stdout)
        self.assertEqual([(x["operation"], x["requested_effort"]) for x in data["ai_usage"]],
                         [("batch", "high"), ("repair", "low")])
        self.assertTrue(all(metric["requests"] == 1 for metric in data["ai_usage"]))

    def test_repeated_repair_does_not_escalate(self):
        self.write("fixture", "data\n")
        self.mode.write_text("unknown-unit")
        data = json.loads(self.cli("batch", "--json", "--repair-attempts", "2",
                                   "--effort", "minimal", "--repair-effort", "low", code=2).stdout)
        self.assertEqual([x["requested_effort"] for x in data["ai_usage"]], ["minimal", "low", "low"])
        self.assertEqual(data["repair_attempts"], 2)

    def test_codex_known_restriction_and_unmanaged_override(self):
        codex = Codex({"model": "gpt-6.2-sol"})
        self.assertEqual(codex.reasoning("none").status, "unsupported")
        self.assertIsNone(codex.reasoning("none").parameter)
        self.assertEqual(codex.reasoning("low").value, "low")
        self.write("fixture", "data\n")
        result = self.cli("add", "--json", "--model", "gpt-6.2-sol", "--effort", "none")
        self.assertIn("unmanaged", result.stderr)
        self.assertFalse(any(arg.startswith("model_reasoning_effort=") for arg in self.request()["args"]))

    def test_compatible_model_profiles_isolate_translation_and_usage(self):
        model_profiles = ["gateway/reasoner=reasoning_effort:low,medium",
                          "local:8b=think:none,low,high"]
        with patch("git_smart.backends.openai_compatible.build_opener") as opener:
            for model, effort, field, value in (
                ("gateway/reasoner", "medium", "reasoning_effort", "medium"),
                ("local:8b", "none", "think", False),
                ("local:8b", "high", "think", "high"),
                ("unknown", "high", None, None),
                ("gateway/reasoner", "none", None, None),
            ):
                response = {"choices": [{"message": {"content": "{}"}}], "model": model,
                            "usage": {"prompt_tokens": 8, "completion_tokens": 2,
                                      "completion_tokens_details": {"reasoning_tokens": 1}}}
                opener.return_value.open.return_value = io.BytesIO(json.dumps(response).encode())
                backend = OpenAICompatible({"base_url": "http://localhost/v1", "model": model,
                                            "resolved_effort": effort, "reasoning_profiles": model_profiles})
                backend.analyze("fixture", {})
                sent = json.loads(opener.return_value.open.call_args.args[0].data)
                for key in ("reasoning_effort", "think"):
                    if key == field:
                        self.assertEqual(sent[key], value)
                    else:
                        self.assertNotIn(key, sent)
                self.assertEqual(backend.metrics["reasoning_tokens"], 1)
                self.assertNotIn("cached_input_tokens", backend.metrics)
