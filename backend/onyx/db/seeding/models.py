from uuid import UUID

from pydantic import BaseModel, ConfigDict, JsonValue

from onyx.file_store.models import FileDescriptor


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
