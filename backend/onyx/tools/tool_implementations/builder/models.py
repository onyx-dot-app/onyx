"""The arguments of the builder tools."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from onyx.tools.models import IntegrationLinkConfiguration

MAX_SKILL_FILES = 100
MAX_SKILL_BYTES = 1024 * 1024


class SkillSaveArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    files: dict[str, str] = Field(
        description="Each file of the skill or plugin: its path relative to the "
        "bundle root, and its full UTF-8 text."
    )


class TaskSaveArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: UUID | None = Field(
        default=None, description="The task to update; omit to create a task."
    )
    name: str | None = None
    prompt: str | None = None
    editor_mode: Literal["interval", "daily_weekly"] | None = None
    editor_payload: dict[str, JsonValue] | None = Field(
        default=None, description="The schedule in the user's local time."
    )
    timezone: str | None = Field(
        default=None,
        description="The user's IANA time zone, such as America/New_York. "
        "Required with editor_payload.",
    )
    status: Literal["active", "paused"] | None = None
    integrations: list[IntegrationLinkConfiguration] | None = Field(
        default=None,
        description="The integrations that the task uses. An update replaces "
        "the full set.",
    )


class LookupArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["tasks", "integrations"]
