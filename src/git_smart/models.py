"""Strict validation for the JSON types used by the analysis schemas."""

import re

from .git import SmartError


class SchemaError(SmartError):
    def __init__(self, code, field, explanation):
        self.field = field
        super().__init__(f"AI response failed structured validation. {field} {explanation}",
                         code=code, category="backend_errors")


def validate(value, schema, field="response"):
    kind = schema["type"]
    if kind == "object" and isinstance(value, dict):
        properties = schema["properties"]
        missing = sorted(properties.keys() - value.keys())
        if missing:
            raise SchemaError("missing-required-field", field, "is missing " + ", ".join(missing) + ".")
        if value.keys() - properties.keys():
            raise SchemaError("unexpected-field", field, "has unexpected fields.")
        for key, child in properties.items():
            validate(value[key], child, f"{field}.{key}")
        return
    if kind == "array" and isinstance(value, list) and len(value) <= 4096:
        for index, item in enumerate(value, 1):
            validate(item, schema["items"], f"{field}[{index}]")
        return
    if kind == "string" and isinstance(value, str) and len(value) <= 16000:
        if not re.search(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff]", value):
            if "enum" not in schema or value in schema["enum"]:
                return
    if kind == "boolean" and type(value) is bool:
        return
    raise SchemaError("invalid-field-value", field, f"must be a valid {kind}.")
