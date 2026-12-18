from pydantic import BaseModel, Field


class ReadEarlierMessagesArguments(BaseModel):
    message_ids: list[str] | None = Field(
        default=None,
        description="IDs from the list of removed messages. Reads each message.",
    )
    query: str | None = Field(
        default=None,
        description=(
            "Words to find in the removed messages, not case-sensitive. Returns "
            "the IDs of the messages that contain them, with the text around "
            "each match."
        ),
    )
    text_offset: int = Field(
        default=0,
        ge=0,
        description="Characters to skip in each message, to continue a long one.",
    )
