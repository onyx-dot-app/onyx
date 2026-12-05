"""Tool hooks: scripts that run before the calls of an action.

A hook reads the call's arguments and the chat request's headers, and gives
the arguments that the tool runs with, or denies the call. The model does not
see the arguments that the hook declares in ``sets_arguments``. A hook comes
from an agent or from a plugin.
"""

import re
from enum import Enum

from pydantic import BaseModel, ConfigDict, field_validator

from onyx.tools.argument_overrides import is_credential_header

MAX_HOOK_SCRIPT_CHARS = 20_000
MAX_HOOK_NAMES = 50
# An HTTP header name is a token (RFC 9110).
_HEADER_NAME_RE = re.compile(r"[A-Za-z0-9!#$%&'*+.^_`|~-]+")


class ToolHookDefinition(BaseModel):
    """What an admin stores for the hook of one action of an agent."""

    script: str
    # The top-level arguments that the script sets. The model does not see
    # them, and the script's output must hold each one.
    sets_arguments: list[str] = []
    # The request headers that the script reads, by lowercase name. The chat
    # saves only these.
    reads_headers: list[str] = []

    @field_validator("script")
    @classmethod
    def _check_script(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("A hook needs a script")
        if len(value) > MAX_HOOK_SCRIPT_CHARS:
            raise ValueError(
                f"A hook script has at most {MAX_HOOK_SCRIPT_CHARS} characters"
            )
        return value

    @field_validator("sets_arguments")
    @classmethod
    def _check_arguments(cls, value: list[str]) -> list[str]:
        names = sorted({name.strip() for name in value})
        if "" in names:
            raise ValueError("An argument that a hook sets needs a name")
        if len(names) > MAX_HOOK_NAMES:
            raise ValueError(f"A hook sets at most {MAX_HOOK_NAMES} arguments")
        return names

    @field_validator("reads_headers")
    @classmethod
    def _check_headers(cls, value: list[str]) -> list[str]:
        names = sorted({name.strip().lower() for name in value})
        for name in names:
            if not _HEADER_NAME_RE.fullmatch(name):
                raise ValueError(f"{name!r} is not a header name")
            if is_credential_header(name):
                raise ValueError(
                    f"The {name!r} header holds a credential: a hook cannot read it"
                )
        if len(names) > MAX_HOOK_NAMES:
            raise ValueError(f"A hook reads at most {MAX_HOOK_NAMES} headers")
        return names


class ToolHookSourceKind(str, Enum):
    PLUGIN = "plugin"
    AGENT = "agent"


class ToolHookSource(BaseModel):
    """Where a hook comes from."""

    model_config = ConfigDict(frozen=True)

    kind: ToolHookSourceKind
    # The plugin's name; None for the hook of an agent.
    plugin_name: str | None = None

    @property
    def label(self) -> str:
        """How an error names the hook."""
        if self.kind is ToolHookSourceKind.AGENT:
            return "the agent's hook"
        return f"the hook of the plugin {self.plugin_name!r}"


AGENT_HOOK_SOURCE = ToolHookSource(kind=ToolHookSourceKind.AGENT)


class ResolvedToolHook(BaseModel):
    """One hook of one tool in one turn, with the turn's header values."""

    model_config = ConfigDict(frozen=True)

    source: ToolHookSource

    # How the script's event names the tool.
    integration: str
    action: str
    script: str
    sets_arguments: frozenset[str] = frozenset()
    # The turn's values of the headers that the script reads, by lowercase
    # name. A header that the turn has no value for is absent.
    headers: dict[str, str] = {}
