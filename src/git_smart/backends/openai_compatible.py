"""Use an OpenAI-compatible chat completions endpoint."""

import json
import os
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from ..effort import Reasoning, profiles
from ..git import SmartError
from ..safety import contains_secret
from .base import RequestBackend


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class OpenAICompatible(RequestBackend):
    def reasoning(self, requested):
        profile = profiles(self.options.get("reasoning_profiles", [])).get(self.options.get("model"))
        if requested in ("auto", "inherit"):
            return Reasoning(requested, supported=profile[1] if profile else None)
        if not profile:
            return Reasoning(requested, status="unknown")
        parameter, supported = profile
        if requested not in supported:
            return Reasoning(requested, status="unsupported", supported=supported)
        value = False if parameter == "think" and requested == "none" else requested
        return Reasoning(requested, parameter, value, "requested", supported)

    def request(self, prompt, schema):
        base_url = self.options.get("base_url", "")
        endpoint = urlsplit(base_url)
        model = self.options.get("model")
        if (endpoint.scheme not in ("https", "http") or not endpoint.hostname
                or endpoint.username is not None or endpoint.query or endpoint.fragment
                or not isinstance(model, str) or not model):
            raise SmartError("Configure a valid HTTP(S) base URL and model for the compatible backend.")
        credential = os.getenv(self.options.get("api_key_env", "GIT_SMART_API_KEY"))
        headers = {"Content-Type": "application/json"}
        if credential:
            headers["Authorization"] = f"Bearer {credential}"
        mode = self.options.get("response_format", "json_schema")
        formats = {
            "json_schema": {"type": "json_schema", "json_schema": {
                "name": "git_smart", "strict": True, "schema": schema}},
            "json_object": {"type": "json_object"},
        }
        if mode not in formats:
            raise SmartError("Unsupported compatible backend response format.")
        reasoning = self.reasoning(self.options.get("resolved_effort", "auto"))
        payload = {"model": model, "messages": [
            {"role": "system", "content": "Return JSON matching this schema: " + json.dumps(schema)},
            {"role": "user", "content": prompt},
        ], "response_format": formats[mode]}
        if reasoning.parameter is not None:
            payload[reasoning.parameter] = reasoning.value
        request = Request(base_url.rstrip("/") + "/chat/completions",
                          data=json.dumps(payload).encode(), headers=headers)
        try:
            with build_opener(NoRedirect()).open(request, timeout=self.timeout) as response:
                result = json.loads(response.read(2_000_001))
        except HTTPError as exc:
            if exc.code == 429 or exc.code >= 500:
                raise OSError("Transient backend failure") from exc
            raise SmartError(f"AI endpoint rejected the request (HTTP {exc.code}).") from exc
        if not isinstance(result, dict):
            raise ValueError("Expected a response object")
        usage = result.get("usage") or {}
        if isinstance(usage, dict):
            prompt_details = usage.get("prompt_tokens_details")
            completion_details = usage.get("completion_tokens_details")
            self.usage(input_tokens=usage.get("prompt_tokens"), output_tokens=usage.get("completion_tokens"),
                       cached_input_tokens=(prompt_details.get("cached_tokens") if isinstance(prompt_details, dict) else None),
                       reasoning_tokens=(completion_details.get("reasoning_tokens") if isinstance(completion_details, dict) else None))
        model_reported = result.get("model")
        if (isinstance(model_reported, str) and len(model_reported) <= 128
                and model_reported.isprintable() and not contains_secret(model_reported)):
            self.metrics["model"] = model_reported
        return json.loads(result["choices"][0]["message"]["content"])
