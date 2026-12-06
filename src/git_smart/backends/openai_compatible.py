"""Use an OpenAI-compatible chat completions endpoint."""

import json
import os
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from ..git import SmartError
from .base import RequestBackend


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class OpenAICompatible(RequestBackend):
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
        request = Request(
            base_url.rstrip("/") + "/chat/completions",
            data=json.dumps({"model": model, "messages": [
                {"role": "system", "content": "Return JSON matching this schema: " + json.dumps(schema)},
                {"role": "user", "content": prompt},
            ], "response_format": formats[mode]}).encode(),
            headers=headers,
        )
        try:
            with build_opener(NoRedirect()).open(request, timeout=self.timeout) as response:
                result = json.loads(response.read(2_000_001))
        except HTTPError as exc:
            if exc.code == 429 or exc.code >= 500:
                raise OSError("Transient backend failure") from exc
            raise SmartError(f"AI endpoint rejected the request (HTTP {exc.code}).") from exc
        return json.loads(result["choices"][0]["message"]["content"])
