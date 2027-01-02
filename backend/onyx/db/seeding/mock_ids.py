"""Local mock chats must never fall back to a live model after a reset or restart."""

from uuid import UUID, uuid4

from sqlalchemy import ColumnElement, Text, cast
from sqlalchemy.orm import InstrumentedAttribute

# UUIDv8 reserves application-defined layouts. Keep 90 random bits for each chat.
_PREFIX = 0x4F4E5958


def new_mock_chat_id() -> UUID:
    value = uuid4().int & ((1 << 96) - 1)
    return UUID(int=(_PREFIX << 96) | (value & ~(15 << 76)) | (8 << 76))


def is_mock_chat_id(session_id: UUID | None) -> bool:
    return (
        isinstance(session_id, UUID)
        and session_id.version == 8
        and session_id.int >> 96 == _PREFIX
    )


def allows_model_history(
    session_id: InstrumentedAttribute[UUID],
) -> ColumnElement[bool]:
    """Keep local reports out of paid model context, including background memory."""
    # UUID.version is defined only for the RFC variant (8, 9, a or b).
    return ~cast(session_id, Text).regexp_match(f"^{_PREFIX:08x}-....-8...-[89ab]")
