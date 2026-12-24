from typing import Any
from urllib.parse import unquote


def ref_tokens(ref: str) -> list[str] | None:
    """The decoded tokens of a local ``$ref`` (a JSON Pointer in a URI
    fragment, such as ``#/$defs/A~1B`` -> ``["$defs", "A/B"]``), else None."""
    if not ref.startswith("#/"):
        return None
    return [
        part.replace("~1", "/").replace("~0", "~")
        for part in unquote(ref[2:]).split("/")
    ]


def resolve_ref(openapi_spec: dict[str, Any], value: Any) -> Any:
    """What the local ``$ref`` of ``value`` points to, else ``value``."""
    ref = value.get("$ref") if isinstance(value, dict) else None
    tokens = ref_tokens(ref) if isinstance(ref, str) else None
    if tokens is None:
        return value
    target: Any = openapi_spec
    for key in tokens:
        if isinstance(target, dict) and key in target:
            target = target[key]
        elif isinstance(target, list):
            # RFC 6901 array indices are ASCII decimal, without leading zeros.
            # Reject indices too long to be in bounds before converting to int.
            if (
                not key.isascii()
                or not key.isdigit()
                or (len(key) > 1 and key.startswith("0"))
                or len(key) > len(str(len(target)))
            ):
                return value
            index = int(key)
            if index >= len(target):
                return value
            target = target[index]
        else:
            return value
    return target
