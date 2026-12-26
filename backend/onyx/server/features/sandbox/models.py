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


# The chat skills in the VM: one read-only folder per skill, which
# load_skill copies in.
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

    # A JPEG of the first page, when the caller asked for it and poppler
    # drew it.
    first_page: bytes | None
    # The whole file as a PDF, for an Office source, unless it is larger than
    # RENDER_PREVIEW_MAX_PDF_BYTES.
    pdf: bytes | None


SandboxFileType = Literal["file", "directory", "other"]


# Why a path names nothing, other than a missing file.
SandboxPathFault = Literal["escapes", "loop", "other"]


class SandboxPathInfo(BaseModel):
    """What the guest kernel reports for a session path: the entry itself,
    and what it names through the links inside the session directory."""

    model_config = ConfigDict(frozen=True)

    exists: bool
    is_link: bool
    link_target: str | None
    # What the path names through its links; None when it names nothing
    # (missing or a broken link) or with `error`.
    type: SandboxFileType | None
    mode: int | None
    identity: tuple[int, int] | None
    # Why the path names nothing, other than a missing file: a link leads
    # out of the session directory, the links loop, or another error.
    error: SandboxPathFault | None


class ExecOutputDelta(BaseModel):
    """New output of a command (stdout and stderr in arrival order)."""

    model_config = ConfigDict(frozen=True)

    text: str


ExecCompletionName = Literal["exited", "signaled", "canceled", "deadline_exceeded"]


class HookCommandResult(BaseModel):
    """The end of a plugin hook command (``HarnessSandbox.run_hook_command``).
    stdout and stderr are kept apart, each cut at the call's byte limit."""

    model_config = ConfigDict(frozen=True)

    completion: ExecCompletionName
    # Set when the command exited; None when it was signaled, canceled or
    # ran past its timeout.
    exit_code: int | None
    stdout: str
    stderr: str
    truncated: bool


class ExecCommandResult(BaseModel):
    """The last event of `exec_command` and `write_stdin`."""

    model_config = ConfigDict(frozen=True)

    # The output of this call that the byte cap kept: the first and the last
    # half of EXEC_CALL_OUTPUT_MAX_BYTES, in arrival order, with
    # `omitted_chars` characters dropped between them.
    head: str
    tail: str
    omitted_chars: int
    session_id: str | None
    # Set when the command exited. None while it runs, or when a signal,
    # an interrupt or its deadline ended it.
    exit_code: int | None
    # Set after the end. None while the command runs, or when the daemon
    # reported no kind of end.
    completion: ExecCompletionName | None
    wall_time_seconds: float
    # True when the byte cap dropped output, or the daemon lost some; a
    # reader's own cut does not count.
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
    # The subscription's seats; None when unknown (no billing).
    seats: int | None = None


class RunningSandbox(BaseModel):
    """One running sandbox instance that a metering pass saw."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str
    # Unique for this run of the VM or container; a restart gets a new key.
    instance_key: str
    started_at: datetime | None
