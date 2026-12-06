"""Backend selection."""

from ..git import SmartError
from .codex import Codex
from .openai_compatible import OpenAICompatible


def backend(name, options):
    providers = {"codex": Codex, "openai_compatible": OpenAICompatible}
    if name not in providers:
        raise SmartError("Unknown AI backend.")
    return providers[name](options)
