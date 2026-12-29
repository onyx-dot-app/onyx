"""The save mode "Onyx for a user" of db/chat.py:save_chat_artifact: its
arguments. The change row that it writes with the version is in
db/library_changes.py. This module does not import db/chat.py."""

from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, model_validator

from onyx.db.library_changes import NewFileChange
from onyx.db.library_checkouts import CopyOfSave
from onyx.tools.tool_implementations.sandbox.models import (
    PUBLISH_FILES_MAX_BYTES,
    PUBLISH_FILES_MAX_TITLE_CHARS,
    PublishedFile,
)

# The limits of a publish from a chat hold for a save for a user.
TITLE_MAX_CHARS = PUBLISH_FILES_MAX_TITLE_CHARS
MAX_CONTENT_BYTES = PUBLISH_FILES_MAX_BYTES


class SaveChatGone(ValueError):
    """The chat of an OnBehalfSave is not a live root chat of its user."""


class OnBehalfSave(BaseModel):
    """A save that Onyx makes for a user. The save checks that the user owns
    the file; the version shows as made by Onyx and records the user."""

    model_config = ConfigDict(frozen=True)

    user_id: UUID
    # The chat that submitted the save: a chat of the user that is not
    # deleted. The change row records it.
    chat_session_id: UUID | None = None
    # The version gets the tag of the chat, so the readers of the chat can
    # read it. False for a merged version: it has text of other writers.
    tag_version_with_chat: bool = False
    change: NewFileChange | None = None
    copy_of_save: CopyOfSave | None = None

    @model_validator(mode="after")
    def _a_tag_names_a_chat(self) -> Self:
        if self.tag_version_with_chat and self.chat_session_id is None:
            raise ValueError("tag_version_with_chat needs chat_session_id")
        if self.copy_of_save is not None and self.chat_session_id is None:
            raise ValueError("copy_of_save needs chat_session_id")
        return self

    @property
    def version_chat_id(self) -> UUID | None:
        """The chat tag of the version."""
        return self.chat_session_id if self.tag_version_with_chat else None


class OnBehalfSaved(PublishedFile):
    """The result of a save with OnBehalfSave. Not serialized."""

    # The generation of the checkout that `copy_of_save` moved. None: no
    # checkout moved (no copy, or a row that a new copy replaced).
    checkout_generation: int | None = None
