"""Lightweight JSON Schema check."""

from __future__ import annotations

from typing import Any


def validate_json_schema(data: Any, schema: dict[str, Any]) -> tuple[bool, str]:
    """Deterministic lightweight JSON Schema validator for structured answers and MCP tool arguments."""
    expected_type = schema.get("type")
    if expected_type is not None:
        allowed = expected_type if isinstance(expected_type, list) else [expected_type]
        type_ok = False
        for t in allowed:
            if t == "object" and isinstance(data, dict) or t == "array" and isinstance(data, list) or t == "string" and isinstance(data, str) or t == "integer" and isinstance(data, int) and not isinstance(data, bool) or t == "number" and isinstance(data, (int, float)) and not isinstance(data, bool) or t == "boolean" and isinstance(data, bool) or t == "null" and data is None:
                type_ok = True
        if not type_ok:
            return False, f"expected type {expected_type!r}, got {type(data).__name__}"

    if isinstance(schema.get("enum"), list) and data not in schema["enum"]:
        return False, f"value {data!r} not in enum"

    if isinstance(data, dict):
        for req_key in schema.get("required", []) or []:
            if req_key not in data:
                return False, f"missing required property {req_key!r}"
        props = schema.get("properties")
        if isinstance(props, dict):
            for key, sub_schema in props.items():
                if key in data and isinstance(sub_schema, dict):
                    ok, msg = validate_json_schema(data[key], sub_schema)
                    if not ok:
                        return False, f"{key}: {msg}"
            if schema.get("additionalProperties") is False:
                extra_keys = set(data.keys()) - set(props.keys())
                if extra_keys:
                    return False, f"unexpected properties: {sorted(extra_keys)}"

    if isinstance(data, list):
        items_schema = schema.get("items")
        if isinstance(items_schema, dict):
            for idx, item in enumerate(data):
                ok, msg = validate_json_schema(item, items_schema)
                if not ok:
                    return False, f"[{idx}]: {msg}"

    if isinstance(data, (int, float)) and not isinstance(data, bool):
        if "minimum" in schema and data < schema["minimum"]:
            return False, f"value {data} < minimum {schema['minimum']}"
        if "maximum" in schema and data > schema["maximum"]:
            return False, f"value {data} > maximum {schema['maximum']}"

    if isinstance(data, str):
        if "minLength" in schema and len(data) < int(schema["minLength"]):
            return False, "string shorter than minLength"
        if "maxLength" in schema and len(data) > int(schema["maxLength"]):
            return False, "string longer than maxLength"

    return True, "ok"
