from uuid import UUID

from pydantic import BaseModel

from onyx.configs.constants import (
    CHAT_ARTIFACT_FILE_ORIGINS,
    CHAT_SESSION_ID_FILE_METADATA_KEY,
    FileOrigin,
)


class ChatOutputFileOwner(BaseModel):
    """The chat that owns a chat output file (`CHAT_OUTPUT_FILE_ORIGINS`).
    `chat_session_id` is None for a file without one: a generated image from
    before the session stamp (`unstamped_image`), a published file without
    an artifact or of a Library file without a chat, or a stamp that is not a
    UUID."""

    chat_session_id: UUID | None
    unstamped_image: bool = False


class ChatOutputFileRow(BaseModel):
    origin: FileOrigin
    # The record's JSON metadata; can be NULL.
    file_metadata: object
    # A published file and its thumbnail: their version's artifact, number
    # and the artifact's chat.
    artifact_id: UUID | None
    version: int | None
    artifact_chat_session_id: UUID | None

    def owner(self) -> ChatOutputFileOwner:
        """A published file and its thumbnail belong to their version's
        artifact's chat; any other output file belongs to the chat of its
        session stamp."""
        if self.origin in CHAT_ARTIFACT_FILE_ORIGINS:
            return ChatOutputFileOwner(chat_session_id=self.artifact_chat_session_id)
        stamp = (
            self.file_metadata.get(CHAT_SESSION_ID_FILE_METADATA_KEY)
            if isinstance(self.file_metadata, dict)
            else None
        )
        if stamp is None:
            return ChatOutputFileOwner(
                chat_session_id=None,
                unstamped_image=self.origin == FileOrigin.CHAT_IMAGE_GEN,
            )
        try:
            return ChatOutputFileOwner(chat_session_id=UUID(str(stamp)))
        except ValueError:
            return ChatOutputFileOwner(chat_session_id=None)
