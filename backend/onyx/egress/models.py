"""Models shared by the sandbox egress gate and the integration kinds."""

from enum import Enum

from pydantic import BaseModel, ConfigDict


class McpRpcKind(str, Enum):
    PLUMBING = "PLUMBING"  # forward ungated (creds injected)
    TOOL_CALL = "TOOL_CALL"  # gate per tool name
    UNCLASSIFIABLE = "UNCLASSIFIABLE"  # fail closed — deny


class McpRpcClassification(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: McpRpcKind
    # Tool names of every `tools/call` in the (possibly batched) body, in order.
    tool_names: tuple[str, ...] = ()
