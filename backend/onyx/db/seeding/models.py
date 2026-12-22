from datetime import datetime
from threading import Event, Thread
from typing import Any, Literal
from uuid import UUID

import uvicorn
from pydantic import BaseModel, ConfigDict, Field, JsonValue

from onyx.file_store.models import FileDescriptor
from onyx.scheduled_tasks.models import RunSummary, ScheduledTaskDetail
from onyx.scheduled_tasks.schedule import EditorMode


class Turn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str
    answer: str
    steps: list[list[dict[str, JsonValue]]] = []
    error: str | None = None
    stop: str | None = None
    files: list[FileDescriptor] = []
    alternative: str | None = None
    compare: bool = False


class Example(Turn):
    name: str
    followups: list[Turn] = []

    def turns(self) -> list[Turn]:
        return [self, *self.followups]


class SeedState(BaseModel):
    ids: list[UUID]
    total: int
    kept: int


Shape = Literal["graphql", "openapi", "mcp_server"]


class Record(BaseModel):
    id: str
    title: str
    detail: str


class Provider(BaseModel):
    name: str
    description: str
    shape: Shape
    records: tuple[Record, ...]

    @property
    def slug(self) -> str:
        return self.name.lower().replace(" ", "_")

    def search(self, query: str = "") -> list[Record]:
        term = query.strip().casefold()
        return [
            record
            for record in self.records
            if term in f"{record.id} {record.title} {record.detail}".casefold()
        ]


class LocalGraphQLRequest(BaseModel):
    query: str
    variables: dict[str, Any] | None = None
    operation_name: str | None = Field(None, alias="operationName")


class LocalEndpoint(BaseModel):
    name: str
    url: str
    shape: Shape


class LocalRegistration(BaseModel):
    url: str
    fingerprint: str


class LocalServices(BaseModel):
    running: bool = False
    registered: bool = False
    providers: list[LocalEndpoint] = []


class Listener(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    port: int
    server: uvicorn.Server
    thread: Thread
    retired: Event
    registered: bool = False


SeedScope = Literal[
    "chats",
    "projects",
    "agents",
    "automations",
    "skills",
    "integrations",
    "plugins",
    "admin",
]
SeedPreset = Literal["populated", "large", "degraded", "restricted", "empty"]


class MockRun(BaseModel):
    task_id: str
    chat_session_id: UUID
    summary: str
    started_at: datetime
    finished_at: datetime


class DemoRecord(BaseModel):
    id: str
    scope: SeedScope
    category: str
    title: str
    detail: str
    state: str


class DemoAutomation(ScheduledTaskDetail):
    editor_mode: EditorMode
    unviewed_run_count: int
    history: list[RunSummary]


class WorkspaceSeedState(BaseModel):
    automations: list[DemoAutomation] = Field(default_factory=list)
    revision: UUID | None = None
    profiles: dict[str, SeedPreset]
    ids: dict[str, list[str]]
    run_chats: dict[str, UUID]
    records: list[DemoRecord]
    mock_chats: list[UUID]
    runs: list[MockRun]
    gallery: SeedState
    retained: dict[str, list[str]] = Field(default_factory=dict)


class WorkspaceSeedRequest(BaseModel):
    revision: UUID | None = None
    model_config = ConfigDict(extra="forbid")
    scope: SeedScope | Literal["all"]
    preset: SeedPreset
    action: Literal["seed", "clear", "reset"]
    include_modified: bool = Field(default=False, strict=True)


class DemoCommand(BaseModel):
    revision: UUID | None = None
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=100)
    action: Literal["create", "run", "pause", "resume", "sync"]
