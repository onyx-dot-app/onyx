"""Pydantic models of the harness sandbox state."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict


class ExecSessionRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    exec_session_id: str
    chat_session_id: str
    execution_id: str
    # The ID that the command's app requests carry to the egress proxy.
    # None for a record cached before commands had one.
    command_id: UUID | None = None
    # The agent whose call started the command; only that agent's calls can
    # write to it. None for a command of no agent and for a record cached
    # before records had an agent; any call can write to those.
    agent_id: int | None = None
    attempt: int
    generation: int
    stdout_offset: int = 0
    stderr_offset: int = 0
    last_used: float


class ExecSessionTable(BaseModel):
    sessions: dict[str, ExecSessionRecord] = {}


class HarnessActivity(BaseModel):
    marks: dict[str, float] = {}


class SessionInstanceTable(BaseModel):
    sessions: dict[str, tuple[int, int]] = {}


class SessionSave(BaseModel):
    """The committed save of one chat session's directory."""

    model_config = ConfigDict(frozen=True)

    file_id: str | None
    size_bytes: int
    sha256: str
    roots: list[str]
    saved_at: float


class CapturedArchive(BaseModel):
    """A session archive that a SessionTransfer captured and stored."""

    file_id: str
    size_bytes: int
    sha256: str
    roots: list[str]


class IdSet(BaseModel):
    """A set of IDs kept in one cache record (saved sessions)."""

    ids: list[str] = []
