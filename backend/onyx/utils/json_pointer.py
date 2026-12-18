from typing import Any
from urllib.parse import unquote


def ref_tokens(ref: str) -> list[str] | None:
    """The decoded tokens of a local ``$ref`` (a JSON Pointer in a URI
    fragment, such as ``#/$defs/A~1B`` -> ``["$defs", "A/B"]``), else None."""
    if ref == "#":
        # The root reference points at the whole document, so it has
        # no tokens to walk.
        return []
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
        elif isinstance(target, list) and key.isdigit() and int(key) < len(target):
            target = target[int(key)]
        else:
            return value
    return target
