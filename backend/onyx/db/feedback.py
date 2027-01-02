from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import Select, and_, asc, delete, desc, select
from sqlalchemy.orm import Session, aliased

from onyx.auth.permissions import has_global_permission
from onyx.configs.constants import MessageType, SearchFeedbackType
from onyx.db.chat import (
    get_chat_message,
    lock_live_chat_session,
    ownership_root_id,
)
from onyx.db.connector_credential_pair import (
    CCPairAccessLevel,
    select_cc_pair_ids_for_user,
)
from onyx.db.enums import Permission
from onyx.db.models import (
    ChatMessage,
    ChatMessageFeedback,
    ConnectorCredentialPair,
    DocumentByConnectorCredentialPair,
    DocumentRetrievalFeedback,
    User,
)
from onyx.db.models import Document as DbDocument
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.query_and_chat.models import MessageOrigin
from onyx.utils.fleet_query_telemetry import emit_feedback
from onyx.utils.logger import setup_logger

logger = setup_logger()


def _fetch_db_doc_by_id(doc_id: str, db_session: Session) -> DbDocument:
    stmt = select(DbDocument).where(DbDocument.id == doc_id)
    result = db_session.execute(stmt)
    doc = result.scalar_one_or_none()

    if not doc:
        raise ValueError("Invalid Document ID Provided")

    return doc


def _add_user_filters(stmt: Select, user: User, get_editable: bool = True) -> Select:
    """Boost and hide are Operator actions. A document is readable when a pair the
    user may operate serves it, and editable when every pair serving it is one the
    user may operate, so an edit cannot reach documents other managers serve."""
    # MANAGE_CONNECTORS is org-wide over connectors, so boost/hide sees every
    # document the same way an admin does; without this the routes would admit
    # the holder and then silently return only their own groups' documents.
    if has_global_permission(
        user, Permission.FULL_ADMIN_PANEL_ACCESS
    ) or has_global_permission(user, Permission.MANAGE_CONNECTORS):
        return stmt

    DocCCPair = aliased(ConnectorCredentialPair)
    document_cc_pair_ids = (
        select(DocCCPair.id)
        .join(
            DocumentByConnectorCredentialPair,
            and_(
                DocumentByConnectorCredentialPair.connector_id
                == DocCCPair.connector_id,
                DocumentByConnectorCredentialPair.credential_id
                == DocCCPair.credential_id,
            ),
        )
        .where(DocumentByConnectorCredentialPair.id == DbDocument.id)
    )
    operable_cc_pair_ids = select_cc_pair_ids_for_user(user, CCPairAccessLevel.OPERATE)

    stmt = stmt.where(
        document_cc_pair_ids.where(DocCCPair.id.in_(operable_cc_pair_ids)).exists()
    )
    if not get_editable:
        return stmt
    return stmt.where(
        ~document_cc_pair_ids.where(DocCCPair.id.not_in(operable_cc_pair_ids)).exists()
    )


def fetch_docs_ranked_by_boost_for_user(
    db_session: Session,
    user: User,
    ascending: bool = False,
    limit: int = 100,
) -> list[DbDocument]:
    order_func = asc if ascending else desc
    stmt = select(DbDocument)

    stmt = _add_user_filters(stmt=stmt, user=user, get_editable=False)

    stmt = stmt.order_by(
        order_func(DbDocument.boost), order_func(DbDocument.semantic_id)
    )
    stmt = stmt.limit(limit)
    result = db_session.execute(stmt)
    doc_list = result.scalars().all()

    return list(doc_list)


def update_document_boost_for_user(
    db_session: Session,
    document_id: str,
    boost: int,
    user: User,
) -> None:
    stmt = select(DbDocument).where(DbDocument.id == document_id)
    stmt = _add_user_filters(stmt, user, get_editable=True)
    result: DbDocument | None = db_session.execute(stmt).scalar_one_or_none()
    if result is None:
        raise OnyxError(
            OnyxErrorCode.BAD_REQUEST, "Document is not editable by this user"
        )

    result.boost = boost

    # updating last_modified triggers sync
    # TODO: Should this submit to the queue directly so that the UI can update?
    result.last_modified = datetime.now(timezone.utc)
    db_session.commit()


def update_document_hidden_for_user(
    db_session: Session,
    document_id: str,
    hidden: bool,
    user: User,
) -> None:
    stmt = select(DbDocument).where(DbDocument.id == document_id)
    stmt = _add_user_filters(stmt, user, get_editable=True)
    result = db_session.execute(stmt).scalar_one_or_none()
    if result is None:
        raise OnyxError(
            OnyxErrorCode.BAD_REQUEST, "Document is not editable by this user"
        )

    result.hidden = hidden

    # updating last_modified triggers sync
    # TODO: Should this submit to the queue directly so that the UI can update?
    result.last_modified = datetime.now(timezone.utc)
    db_session.commit()


def create_doc_retrieval_feedback(
    message_id: int,
    document_id: str,
    document_rank: int,
    db_session: Session,
    clicked: bool = False,
    feedback: SearchFeedbackType | None = None,
) -> None:
    """Creates a new Document feedback row and updates the boost value in Postgres and the document index"""
    db_doc = _fetch_db_doc_by_id(document_id, db_session)

    retrieval_feedback = DocumentRetrievalFeedback(
        chat_message_id=message_id,
        document_id=document_id,
        document_rank=document_rank,
        clicked=clicked,
        feedback=feedback,
    )

    if feedback is not None:
        if feedback == SearchFeedbackType.ENDORSE:
            db_doc.boost += 1
        elif feedback == SearchFeedbackType.REJECT:
            db_doc.boost -= 1
        elif feedback == SearchFeedbackType.HIDE:
            db_doc.hidden = True
        elif feedback == SearchFeedbackType.UNHIDE:
            db_doc.hidden = False
        else:
            raise ValueError("Unhandled document feedback type")

    if feedback in [
        SearchFeedbackType.ENDORSE,
        SearchFeedbackType.REJECT,
        SearchFeedbackType.HIDE,
    ]:
        # updating last_modified triggers sync
        # TODO: Should this submit to the queue directly so that the UI can update?
        db_doc.last_modified = datetime.now(timezone.utc)

    db_session.add(retrieval_feedback)
    db_session.commit()


def delete_document_feedback_for_documents__no_commit(
    document_ids: list[str], db_session: Session
) -> None:
    """NOTE: does not commit transaction so that this can be used as part of a
    larger transaction block."""
    stmt = delete(DocumentRetrievalFeedback).where(
        DocumentRetrievalFeedback.document_id.in_(document_ids)
    )
    db_session.execute(stmt)


def _owning_chat_id(db_session: Session, chat_message: ChatMessage) -> UUID:
    """The chat whose life decides the answer's: its own, or for a subagent's
    answer, such as a named agent's, the root chat that started it."""
    root_id = ownership_root_id(db_session, chat_message.id)
    root = (
        db_session.get(ChatMessage, root_id)
        if root_id is not None and root_id != chat_message.id
        else None
    )
    return root.chat_session_id if root is not None else chat_message.chat_session_id


def create_chat_message_feedback(
    is_positive: bool | None,
    feedback_text: str | None,
    chat_message_id: int,
    user_id: UUID | None,
    db_session: Session,
    required_followup: bool | None = None,
    predefined_feedback: str | None = None,  # Added predefined_feedback parameter
    origin: MessageOrigin = MessageOrigin.WEBAPP,
) -> None:
    if (
        is_positive is None
        and feedback_text is None
        and required_followup is None
        and predefined_feedback is None
    ):
        raise ValueError("No feedback provided")

    chat_message = get_chat_message(
        chat_message_id=chat_message_id,
        user_id=user_id,
        db_session=db_session,
        mention_answers=True,
    )

    if chat_message.message_type != MessageType.ASSISTANT:
        raise ValueError("Can only provide feedback on LLM Outputs")

    # A Slack answer still accepts votes after its Onyx chat is hidden.
    if origin != MessageOrigin.SLACKBOT:
        lock_live_chat_session(db_session, _owning_chat_id(db_session, chat_message))
    message_feedback = ChatMessageFeedback(
        chat_message_id=chat_message_id,
        is_positive=is_positive,
        feedback_text=feedback_text,
        required_followup=required_followup,
        predefined_feedback=predefined_feedback,
    )

    db_session.add(message_feedback)
    db_session.commit()
    # Only a vote leaves the deployment, never the text.
    if is_positive is not None:
        emit_feedback(chat_message_id, is_positive, origin=origin)


def remove_chat_message_feedback(
    chat_message_id: int,
    user_id: UUID | None,
    db_session: Session,
) -> None:
    """Remove all feedback for a chat message."""
    chat_message = get_chat_message(
        chat_message_id=chat_message_id,
        user_id=user_id,
        db_session=db_session,
        mention_answers=True,
    )

    if chat_message.message_type != MessageType.ASSISTANT:
        raise ValueError("Can only remove feedback from LLM Outputs")

    lock_live_chat_session(db_session, _owning_chat_id(db_session, chat_message))
    # Delete all feedback for this message
    db_session.query(ChatMessageFeedback).filter(
        ChatMessageFeedback.chat_message_id == chat_message_id
    ).delete()

    db_session.commit()
