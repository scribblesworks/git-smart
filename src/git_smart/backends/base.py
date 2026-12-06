"""Shared request interface and retry policy."""

import time
from typing import Protocol

from ..effort import Reasoning
from ..git import SmartError


class Backend(Protocol):
    def reasoning(self, requested: str) -> Reasoning: ...

    def analyze(self, prompt: str, schema: dict, *, on_retry=None) -> object: ...


class RequestBackend:
    def __init__(self, options):
        self.options = options
        self.metrics = {}
        try:
            self.timeout = float(options.get("timeout", 120))
            self.retries = int(options.get("retries", 0))
            if not 0 < self.timeout <= 3600 or not 0 <= self.retries <= 5:
                raise ValueError
        except (ValueError, TypeError) as exc:
            raise SmartError("Invalid backend timeout or retry count.") from exc

    def reasoning(self, requested):
        return Reasoning(requested)

    def usage(self, **values):
        self.metrics.update({key: value for key, value in values.items()
                             if type(value) is int and value >= 0})

    def analyze(self, prompt, schema, *, on_retry=None):
        self.metrics = {}
        for attempt in range(self.retries + 1):
            self.metrics["requests"] = attempt + 1
            try:
                return self.request(prompt, schema)
            except (OSError, TimeoutError) as exc:
                if attempt == self.retries:
                    raise SmartError("AI backend unavailable or request timed out.") from exc
                if on_retry:
                    on_retry(attempt + 1, self.retries)
                time.sleep(min(2 ** attempt, 5))
            except (ValueError, TypeError, KeyError, IndexError) as exc:
                raise SmartError("AI backend returned an invalid response.") from exc
