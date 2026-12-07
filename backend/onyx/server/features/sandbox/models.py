"""Pydantic models for sandbox module communication."""

from datetime import datetime
from enum import Enum
from typing import Literal, TypeAlias
from uuid import UUID

from pydantic import BaseModel, ConfigDict

FileSet: TypeAlias = dict[str, bytes]

SESSION_WORKSPACE_ROOT = "/home/onyx/workspaces"


def session_workspace(session_id: UUID) -> str:
    return f"{SESSION_WORKSPACE_ROOT}/{session_id}"


CHAT_SKILLS_PATH = "/var/lib/onyx/skills"


def chat_skill_folder(folder: str) -> str:
    """The VM path of a chat skill's folder (``onyx.skills.naming``)."""
    return f"{CHAT_SKILLS_PATH}/{folder}"


class SandboxProvisionContentionError(Exception):
    """Another provisioner holds this sandbox's provisioning lock. Retryable:
    the lifecycle layer records the attempt FAILED and the caller re-reserves."""


class HarnessSandboxKey(BaseModel):
    """The sandbox of one user."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str
    sandbox_id: UUID


class HarnessSandboxRef(HarnessSandboxKey):
    """The sandbox of one user, seen from one chat session."""

    session_id: UUID


class RenderSessionFile(BaseModel):
    """A file to render, at a path that `read_file` accepts. Publish renders
    its files in place, so it copies no file back into the VM."""

    model_config = ConfigDict(frozen=True)

    ref: HarnessSandboxRef
    path: str


class RenderFileBytes(BaseModel):
    """File content to render, which the render writes into its own scratch
    directory, so it needs no chat session. `suffix` gives the type."""

    model_config = ConfigDict(frozen=True)

    sandbox: HarnessSandboxKey
    suffix: str
    data: bytes


class RenderedPreview(BaseModel):
    model_config = ConfigDict(frozen=True)

    first_page: bytes | None
    pdf: bytes | None


SandboxFileType = Literal["file", "directory", "other"]


SandboxPathFault = Literal["escapes", "loop", "other"]


class SandboxPathInfo(BaseModel):
    """What the guest kernel reports for a session path: the entry itself,
    and what it names through the links inside the session directory."""

    model_config = ConfigDict(frozen=True)

    exists: bool
    is_link: bool
    link_target: str | None
    type: SandboxFileType | None
    mode: int | None
    identity: tuple[int, int] | None
    error: SandboxPathFault | None


class ExecOutputDelta(BaseModel):
    """New output of a command (stdout and stderr in arrival order)."""

    model_config = ConfigDict(frozen=True)

    text: str


ExecCompletionName = Literal["exited", "signaled", "canceled", "deadline_exceeded"]


class ExecCommandResult(BaseModel):
    """The last event of `exec_command` and `write_stdin`."""

    model_config = ConfigDict(frozen=True)

    head: str
    tail: str
    omitted_chars: int
    session_id: str | None
    # Set when the command exited. None while it runs, or when a signal,
    # an interrupt or its deadline ended it.
    exit_code: int | None
    completion: ExecCompletionName | None
    wall_time_seconds: float
    truncated: bool

    @property
    def running(self) -> bool:
        return self.session_id is not None


ExecEvent: TypeAlias = ExecOutputDelta | ExecCommandResult


class SandboxTier(str, Enum):
    """A tenant's tier under the sandbox fair-use limits."""

    PAYING = "paying"
    NON_PAYING = "non_paying"


class TenantSandboxPlan(BaseModel):
    model_config = ConfigDict(frozen=True)

    tier: SandboxTier
    seats: int | None = None


class RunningSandbox(BaseModel):
    """One running sandbox instance that a metering pass saw."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str
    instance_key: str
    started_at: datetime | None
