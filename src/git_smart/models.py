"""Strict validation for the JSON types used by the analysis schemas."""

import re

from .git import SmartError


def validate(value, schema):
    kind = schema["type"]
    if kind == "object" and isinstance(value, dict):
        properties = schema["properties"]
        if set(value) == set(properties):
            for key, child in properties.items():
                validate(value[key], child)
            return
    elif kind == "array" and isinstance(value, list) and len(value) <= 4096:
        for item in value:
            validate(item, schema["items"])
        return
    elif kind == "string" and isinstance(value, str) and len(value) <= 16000:
        if not re.search(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff]", value):
            if "enum" not in schema or value in schema["enum"]:
                return
    elif kind == "boolean" and type(value) is bool:
        return
    raise SmartError("AI response failed structured validation.")
