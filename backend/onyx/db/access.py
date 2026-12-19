"""Queries behind the access decisions in `onyx.access.access`."""

from collections.abc import Iterable
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import cast as sa_cast
from sqlalchemy import or_, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from onyx.configs.constants import (
    CHAT_ARTIFACT_FILE_ORIGINS,
    CHAT_OUTPUT_FILE_ORIGINS,
    CHAT_SESSION_ID_FILE_METADATA_KEY,
    FileOrigin,
)
from onyx.db.models import (
    ChatArtifact,
    ChatArtifactVersion,
    ChatMessage,
    ChatSession,
    ChatSessionSharedStatus,
    Connector,
    Document,
    DocumentByConnectorCredentialPair,
    FileRecord,
    Persona,
    Persona__User,
    Persona__UserFile,
    UserFile,
)


def user_owns_user_file(db_session: Session, file_id: str, user_id: UUID) -> bool:
    return bool(
        db_session.query(
            select(UserFile.id)
            .where(UserFile.file_id == file_id, UserFile.user_id == user_id)
            .exists()
        ).scalar()
    )


def user_can_access_persona_attached_file(
    db_session: Session, file_id: str, user_id: UUID
) -> bool:
    """Return True if `file_id` belongs to a `UserFile` attached to a
    `Persona` the user can read (public, owned, or directly shared via
    `Persona.users`).
    """
    stmt = (
        select(UserFile.id)
        .join(Persona__UserFile, Persona__UserFile.user_file_id == UserFile.id)
        .join(Persona, Persona.id == Persona__UserFile.persona_id)
        .outerjoin(
            Persona__User,
            (Persona__User.persona_id == Persona.id)
            & (Persona__User.user_id == user_id),
        )
        .where(
            UserFile.file_id == file_id,
            Persona.deleted.is_(False),
            or_(
                Persona.is_public.is_(True),
                Persona.user_id == user_id,
                Persona__User.user_id.is_not(None),
            ),
        )
        .limit(1)
    )
    return db_session.execute(stmt).first() is not None


def user_can_access_chat_message_file(
    db_session: Session, file_id: str, user_id: UUID
) -> bool:
    """Return True if `file_id` is in `ChatMessage.files` of a session that
    is not deleted and that the user owns or that is shared as
    `ChatSessionSharedStatus.PUBLIC`.
    """
    chat_file_stmt = (
        select(ChatMessage.id)
        .join(ChatSession, ChatMessage.chat_session_id == ChatSession.id)
        .where(ChatSession.spawned_by_message_id.is_(None))
        .where(ChatMessage.files.op("@>")([{"id": file_id}]))
        .where(ChatSession.deleted.is_(False))
        .where(
            or_(
                ChatSession.user_id == user_id,
                ChatSession.shared_status == ChatSessionSharedStatus.PUBLIC,
            )
        )
        .limit(1)
    )
    return db_session.execute(chat_file_stmt).first() is not None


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


def get_chat_output_file_row(
    db_session: Session, file_id: str
) -> ChatOutputFileRow | None:
    """The row of a chat output file (`CHAT_OUTPUT_FILE_ORIGINS`); None for
    any other file."""
    row = db_session.execute(
        select(
            FileRecord.file_origin,
            FileRecord.file_metadata,
            ChatArtifactVersion.artifact_id,
            ChatArtifactVersion.version,
            ChatArtifact.chat_session_id,
        )
        .select_from(FileRecord)
        # On the literal, so each column's unique index serves the match.
        .outerjoin(
            ChatArtifactVersion,
            or_(
                ChatArtifactVersion.file_id == file_id,
                ChatArtifactVersion.thumbnail_file_id == file_id,
            ),
        )
        .outerjoin(ChatArtifact, ChatArtifact.id == ChatArtifactVersion.artifact_id)
        .where(
            FileRecord.file_id == file_id,
            FileRecord.file_origin.in_(CHAT_OUTPUT_FILE_ORIGINS),
        )
    ).first()
    if row is None:
        return None
    return ChatOutputFileRow(
        origin=row.file_origin,
        file_metadata=row.file_metadata,
        artifact_id=row.artifact_id,
        version=row.version,
        artifact_chat_session_id=row.chat_session_id,
    )


def is_chat_output_file_of_session(
    db_session: Session, file_id: str, chat_session_id: UUID
) -> bool:
    """Whether `file_id` is an output file of exactly this chat session (a
    stamped tool output file or a published file), also before the turn's
    message is saved."""
    row = get_chat_output_file_row(db_session, file_id)
    return row is not None and row.owner().chat_session_id == chat_session_id


def user_can_read_chat_session(
    db_session: Session, chat_session_id: UUID, user_id: UUID
) -> bool:
    """Return True if the session is not deleted and the user owns it or it
    is shared as `ChatSessionSharedStatus.PUBLIC`.
    """
    return bool(readable_chat_session_ids(db_session, [chat_session_id], user_id))


def readable_chat_session_ids(
    db_session: Session, chat_session_ids: Iterable[UUID], user_id: UUID
) -> set[UUID]:
    """The sessions of `chat_session_ids` that `user_can_read_chat_session`
    allows, in one query."""
    ids = set(chat_session_ids)
    if not ids:
        return set()
    stmt = (
        select(ChatSession.id)
        .where(ChatSession.id.in_(ids))
        .where(ChatSession.deleted.is_(False))
        .where(
            or_(
                ChatSession.user_id == user_id,
                ChatSession.shared_status == ChatSessionSharedStatus.PUBLIC,
            )
        )
    )
    return set(db_session.scalars(stmt))


def get_document_ids_for_file(db_session: Session, file_id: str) -> list[str]:
    return list(
        db_session.execute(select(Document.id).where(Document.file_id == file_id))
        .scalars()
        .all()
    )


def get_document_ids_from_file_connector_config(
    db_session: Session, file_id: str
) -> list[str]:
    """Return one representative document per cc_pair (connector +
    credential) whose `Connector.connector_specific_config['file_locations']`
    lists `file_id`. Sampling per cc_pair (not per connector) is required
    because ACLs are scoped to the cc_pair: the same connector paired with
    different credentials can have different ACLs, and a user with access
    via one credential must not be denied because we sampled a doc from
    another.

    TODO(delete-me): exists only because File connector documents indexed
    before the connector stamped `Document.file_id` on every upload keep
    `Document.file_id=NULL`. The `@>` lookup also can't use a btree index,
    so every fast-path miss does a JSONB scan. Once a backfill runs, this
    helper and its caller branch can go away.
    """
    cc_pair_keys = db_session.execute(
        select(
            DocumentByConnectorCredentialPair.connector_id,
            DocumentByConnectorCredentialPair.credential_id,
        )
        .join(
            Connector,
            Connector.id == DocumentByConnectorCredentialPair.connector_id,
        )
        .where(
            Connector.connector_specific_config["file_locations"].op("@>")(
                sa_cast([file_id], postgresql.JSONB)
            )
        )
        .distinct()
    ).all()
    if not cc_pair_keys:
        return []

    document_ids: list[str] = []
    for connector_id, credential_id in cc_pair_keys:
        doc_id = db_session.execute(
            select(DocumentByConnectorCredentialPair.id)
            .where(
                DocumentByConnectorCredentialPair.connector_id == connector_id,
                DocumentByConnectorCredentialPair.credential_id == credential_id,
            )
            .limit(1)
        ).scalar()
        if doc_id is not None:
            document_ids.append(doc_id)
    return document_ids
