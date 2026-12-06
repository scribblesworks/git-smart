"""Backend-independent reasoning preferences and capability decisions."""

from dataclasses import dataclass

from .git import SmartError

VALUES = ("auto", "none", "minimal", "low", "medium", "high", "xhigh", "inherit")
LEVELS = VALUES[1:-1]
DEFAULTS = {"review": "medium", "add": "medium", "commit": "low", "batch": "medium", "repair": "low", "regenerate": "low"}
KEYS = {
    "review": "review.reasoning_effort",
    "add": "smart_add.reasoning_effort", "commit": "smart_commit.reasoning_effort",
    "batch": "smart.reasoning_effort", "repair": "smart.repair_reasoning_effort",
    "regenerate": "smart.regenerate_reasoning_effort",
}


@dataclass(frozen=True)
class Reasoning:
    requested: str
    parameter: str | None = None
    value: str | bool | None = None
    status: str = "unmanaged"
    supported: tuple | None = None

    @property
    def description(self):
        if self.parameter is None:
            return ""
        return f"Effort: {self.requested} (requested)"


def profiles(values):
    result = {}
    for value in values:
        model, separator, mapping = value.partition("=")
        parameter, colon, levels = mapping.partition(":")
        supported = tuple(levels.split(",")) if levels else ()
        if (not model or not separator or not colon or model in result or
                parameter not in ("reasoning_effort", "think") or not supported or
                not set(supported) <= set(LEVELS) or len(set(supported)) != len(supported) or
                (parameter == "think" and not set(supported) <= {"none", "low", "medium", "high"})):
            raise SmartError("Reasoning profiles use MODEL=reasoning_effort:low,medium or MODEL=think:none,low.")
        result[model] = parameter, supported
    return result
