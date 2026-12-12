import hashlib
import itertools
import re
from collections import defaultdict
from collections.abc import Sequence

# Bedrock rejects toolUse.name values that don't match [a-zA-Z0-9_-]+, and
# OpenAI imposes the same constraint on function names. User-supplied Tool.name
# and OpenAPI operationId can contain spaces, dots, etc.
_INVALID_TOOL_NAME_CHARS = re.compile(r"[^a-zA-Z0-9_-]")
# OpenAI function names are limited to 64 ASCII characters.
MAX_TOOL_NAME_LENGTH = 64
_TOOL_NAME_HASH_LENGTH = 8
# The room that a tool name keeps at least after a long namespace.
_MIN_TOOL_NAME_LENGTH = 24
# The start of a long namespace that its shortened form keeps:
# mcp__<start>_<hash>__ leaves _MIN_TOOL_NAME_LENGTH for the tool name.
_SHORT_NAMESPACE_START = (
    MAX_TOOL_NAME_LENGTH
    - len("mcp_____")
    - _TOOL_NAME_HASH_LENGTH
    - _MIN_TOOL_NAME_LENGTH
)


def sanitize_tool_name(name: str) -> str:
    return _INVALID_TOOL_NAME_CHARS.sub("_", name)


def model_tool_name(namespace: str, name: str) -> str:
    """The name that the model calls a tool of an integration by, in one
    format for every kind: ``mcp__<namespace>__<name>``, where the namespace
    is the name of the MCP server or of the app. Each character that a
    provider refuses becomes ``_``. A namespace too long to leave
    _MIN_TOOL_NAME_LENGTH for the tool name becomes its start and a short
    hash of it, whatever the tool, so ``model_tool_name(namespace, "")`` starts
    each tool name of the namespace. Then a tool name that does not fit is
    cut. Chat makes it per turn and never stores it; ``model_tool_names``
    adds a hash when two tools share it. No code reads a kind from it."""
    short = sanitize_tool_name(namespace)
    if len(f"mcp__{short}__") + _MIN_TOOL_NAME_LENGTH > MAX_TOOL_NAME_LENGTH:
        digest = hashlib.sha256(namespace.encode()).hexdigest()
        short = f"{short[:_SHORT_NAMESPACE_START]}_{digest[:_TOOL_NAME_HASH_LENGTH]}"
    prefix = f"mcp__{short}__"
    return prefix + sanitize_tool_name(name)[: MAX_TOOL_NAME_LENGTH - len(prefix)]


def model_tool_names(
    pairs: Sequence[tuple[str, str]], identities: Sequence[str]
) -> list[str]:
    """The ``model_tool_name`` of each (namespace, name) pair of one turn, in
    order. A name that two pairs share ends with a short hash of the stable
    identity of its tool (``identities``: ``action:<integration action id>``,
    or ``connect:<integration id>`` for a connect tool), so each turn gives a
    tool the same name in any order; every other name stays. A hashed name
    can equal another name of the turn, so each round hashes the names that
    are still shared again, with the round in the hash, until all differ.
    Pairs with one identity are one tool and keep one name."""
    plain = [model_tool_name(namespace, name) for namespace, name in pairs]
    names = plain
    for attempt in itertools.count():
        holders: dict[str, set[str]] = defaultdict(set)
        for name, identity in zip(names, identities, strict=True):
            holders[name].add(identity)
        if all(len(held) == 1 for held in holders.values()):
            return names
        names = [
            name
            if len(holders[name]) == 1
            else f"{base[: MAX_TOOL_NAME_LENGTH - _TOOL_NAME_HASH_LENGTH - 1]}_"
            + hashlib.sha256(
                (identity if attempt == 0 else f"{identity}#{attempt}").encode()
            ).hexdigest()[:_TOOL_NAME_HASH_LENGTH]
            for name, base, identity in zip(names, plain, identities, strict=True)
        ]
    raise AssertionError("unreachable")
