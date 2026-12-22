"""Models for default assistant configuration API."""

from pydantic import BaseModel, Field


class DefaultAssistantConfiguration(BaseModel):
    """Simplified view of default assistant configuration for admin UI."""

    tool_ids: list[int] = Field(
        default_factory=list, description="List of enabled tool IDs"
    )
    system_prompt: str | None = Field(
        ...,
        description="System prompt (instructions) for the assistant. None means use default.",
    )
    default_system_prompt: str = Field(
        ..., description="The default system prompt used when system_prompt is null."
    )


class DefaultAssistantUpdateRequest(BaseModel):
    """Request model for updating default assistant configuration."""

    tool_ids: list[int] | None = Field(
        default=None,
        description="List of tool IDs to enable for the default assistant",
    )
    system_prompt: str | None = Field(
        default=None,
        description=(
            "Omit to keep the saved prompt. Null or the current built-in prompt "
            "restores the default. An empty string is a valid override."
        ),
    )


class DefaultAssistantToolsUpdateRequest(BaseModel):
    """Add or remove only the given tools, keeping the rest of the selection."""

    tool_ids: list[int]
    enabled: bool
