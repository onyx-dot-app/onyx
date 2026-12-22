"""Reads for the personal index retrieval re-check. The rules that turn these
rows into check targets live in ee.onyx.personal_index.recheck.selection."""

from collections.abc import Collection, Sequence
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import String, and_, any_, cast, or_, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session, aliased
from sqlalchemy.sql.elements import ColumnElement

from onyx.configs.constants import DocumentSource
from onyx.db.connector_credential_pair import (
    build_user_acl_cc_pair_filter,
    build_user_cc_pair_access_filter,
    granting_cc_pair_clause,
)
from onyx.db.enums import AccessType, CCPairRole, ConnectorCredentialPairStatus
from onyx.db.models import (
    Connector,
    ConnectorCredentialPair,
    Credential,
    Document,
    DocumentByConnectorCredentialPair,
    PublicExternalUserGroup,
)


def personal_index_granting_clause() -> ColumnElement[bool]:
    """``granting_cc_pair_clause`` for the personal index. Also, while a
    template's content pair is PAUSED or INVALID, the template's pairs (its
    content pair and its user pairs) grant nothing: the content of their
    documents was read with the admin's content credential, and its failed
    validation can mean that the source now hides part of that content
    (a field ACL, for example) from users. The documents drop with no source
    call (fail closed). The grants come back when the content pair is ACTIVE
    again. An admin's own pause also stops the grants: the admin cannot be
    asked why the pair was paused."""
    content_pair = aliased(ConnectorCredentialPair)
    failed_content_pair = (
        select(1)
        .select_from(content_pair)
        .where(
            content_pair.connector_id == ConnectorCredentialPair.connector_id,
            content_pair.role == CCPairRole.CONTENT,
            content_pair.status.in_(
                [
                    ConnectorCredentialPairStatus.PAUSED,
                    ConnectorCredentialPairStatus.INVALID,
                ]
            ),
        )
        .exists()
    )
    return and_(
        granting_cc_pair_clause(),
        ~and_(
            ConnectorCredentialPair.role.in_([CCPairRole.USER, CCPairRole.CONTENT]),
            failed_content_pair,
        ),
    )


class DocumentGrantRow(BaseModel):
    """One pair of one document, with what the re-check needs to decide
    whether the pair grants the user the document outright."""

    model_config = ConfigDict(frozen=True)

    document_id: str
    cc_pair_id: int
    connector_id: int
    credential_id: int
    integration_id: int | None
    role: CCPairRole
    access_type: AccessType
    hidden_from_chat: bool
    credential_user_id: UUID | None
    search_time_check: bool
    # The pair may grant access now (personal_index_granting_clause). Rows of every state are
    # returned, so a document whose only link to the user is the user's own
    # non-granting user pair still gets a target and drops.
    is_granting: bool
    # The pair is in the user's open set (build_user_cc_pair_access_filter).
    is_open: bool
    # The pair is in the user's ACL set (build_user_acl_cc_pair_filter).
    is_acl: bool
    # The document's ACL opens it to the user as the index ACL does (EE
    # _get_access_for_documents): public, email, prior email, external group,
    # a public external group, or a censoring-only source (the censor ran
    # before the re-check).
    document_acl_match: bool


def _document_acl_match(
    user_emails: Sequence[str],
    external_group_ids: Sequence[str],
    censoring_only_sources: Collection[DocumentSource],
) -> ColumnElement[bool]:
    public_external_group = (
        select(1)
        .where(
            PublicExternalUserGroup.external_user_group_id
            == any_(Document.external_user_group_ids)
        )
        .correlate(Document)
        .exists()
    )
    clauses: list[ColumnElement[bool]] = [
        Document.is_public.is_(True),
        public_external_group,
    ]
    if censoring_only_sources:
        clauses.append(Connector.source.in_(list(censoring_only_sources)))
    if user_emails:
        clauses.append(
            Document.external_user_emails.overlap(
                cast(postgresql.array(list(user_emails)), postgresql.ARRAY(String))
            )
        )
    if external_group_ids:
        clauses.append(
            Document.external_user_group_ids.overlap(
                cast(
                    postgresql.array(list(external_group_ids)),
                    postgresql.ARRAY(String),
                )
            )
        )
    return or_(*clauses)


def get_document_grant_rows(
    db_session: Session,
    document_ids: Collection[str],
    user_id: UUID | None,
    user_emails: Sequence[str],
    external_group_ids: Sequence[str],
    censoring_only_sources: Collection[DocumentSource],
) -> list[DocumentGrantRow]:
    """Every pair of each document, in any state, in one query; ``is_granting``
    says which pairs may grant now. A document with no row has no pair left.
    ``user_id`` None is the anonymous user: only PUBLIC pairs are open to it, and only SYNC pairs
    are in its ACL set. ``user_emails`` holds the user's email and prior
    emails."""
    if not document_ids:
        return []
    is_open: ColumnElement[bool] = (
        build_user_cc_pair_access_filter(user_id)
        if user_id is not None
        else ConnectorCredentialPair.access_type == AccessType.PUBLIC
    )
    stmt = (
        select(
            DocumentByConnectorCredentialPair.id,
            ConnectorCredentialPair.id,
            ConnectorCredentialPair.connector_id,
            ConnectorCredentialPair.credential_id,
            Connector.integration_id,
            ConnectorCredentialPair.role,
            ConnectorCredentialPair.access_type,
            ConnectorCredentialPair.hidden_from_chat,
            Credential.user_id,
            Connector.search_time_check,
            personal_index_granting_clause(),
            is_open,
            build_user_acl_cc_pair_filter(user_id),
            _document_acl_match(
                user_emails, external_group_ids, censoring_only_sources
            ),
        )
        .select_from(DocumentByConnectorCredentialPair)
        .join(
            ConnectorCredentialPair,
            and_(
                DocumentByConnectorCredentialPair.connector_id
                == ConnectorCredentialPair.connector_id,
                DocumentByConnectorCredentialPair.credential_id
                == ConnectorCredentialPair.credential_id,
            ),
        )
        .join(Credential, Credential.id == ConnectorCredentialPair.credential_id)
        .join(Connector, Connector.id == ConnectorCredentialPair.connector_id)
        .join(Document, Document.id == DocumentByConnectorCredentialPair.id)
        .where(DocumentByConnectorCredentialPair.id.in_(list(document_ids)))
        .order_by(DocumentByConnectorCredentialPair.id, ConnectorCredentialPair.id)
    )
    return [
        DocumentGrantRow(
            document_id=document_id,
            cc_pair_id=cc_pair_id,
            connector_id=connector_id,
            credential_id=credential_id,
            integration_id=integration_id,
            role=role,
            access_type=access_type,
            hidden_from_chat=hidden_from_chat,
            credential_user_id=credential_user_id,
            search_time_check=search_time_check,
            is_granting=bool(granting),
            is_open=bool(open_pair),
            is_acl=bool(acl_pair),
            document_acl_match=bool(acl_match),
        )
        for (
            document_id,
            cc_pair_id,
            connector_id,
            credential_id,
            integration_id,
            role,
            access_type,
            hidden_from_chat,
            credential_user_id,
            search_time_check,
            granting,
            open_pair,
            acl_pair,
            acl_match,
        ) in db_session.execute(stmt).tuples()
    ]


def get_personal_only_document_ids(
    db_session: Session, document_ids: Collection[str]
) -> set[str]:
    """The documents that a user pair holds and that no other pair grants
    now: users' personal documents, in one query. A STANDARD or CONTENT pair
    that may grant (``personal_index_granting_clause``) keeps a document out of the
    result, whatever its access type."""
    if not document_ids:
        return set()
    rows = db_session.execute(
        select(
            DocumentByConnectorCredentialPair.id,
            ConnectorCredentialPair.role,
            personal_index_granting_clause(),
        )
        .select_from(DocumentByConnectorCredentialPair)
        .join(
            ConnectorCredentialPair,
            and_(
                DocumentByConnectorCredentialPair.connector_id
                == ConnectorCredentialPair.connector_id,
                DocumentByConnectorCredentialPair.credential_id
                == ConnectorCredentialPair.credential_id,
            ),
        )
        .where(DocumentByConnectorCredentialPair.id.in_(list(document_ids)))
    ).all()
    personal = {doc_id for doc_id, role, _ in rows if role == CCPairRole.USER}
    shared = {
        doc_id
        for doc_id, role, is_granting in rows
        if role != CCPairRole.USER and is_granting
    }
    return personal - shared


def _window_user_pair_exists(user_id: UUID) -> ColumnElement[bool]:
    """The user has a user pair on ConnectorCredentialPair.connector_id that
    is in its window before the first listing: it may grant (not DELETING),
    is not hidden from chat, and has no successful listing yet."""
    user_pair = aliased(ConnectorCredentialPair)
    user_credential = aliased(Credential)
    return (
        select(1)
        .select_from(user_pair)
        .join(user_credential, user_credential.id == user_pair.credential_id)
        .where(
            user_pair.connector_id == ConnectorCredentialPair.connector_id,
            user_pair.role == CCPairRole.USER,
            user_credential.user_id == user_id,
            user_pair.status != ConnectorCredentialPairStatus.DELETING,
            user_pair.hidden_from_chat.is_(False),
            user_pair.last_successful_index_time.is_(None),
        )
        .exists()
    )


def get_window_content_pair_ids(
    db_session: Session,
    user_id: UUID,
    connector_ids: Collection[int] | None = None,
) -> dict[int, int]:
    """Personal index, stack B: connector id -> content pair id, for each
    template where the user's user pair has not finished its first listing.
    Every document of such a content pair is a candidate for the user until
    then: the index query returns it and the re-check asks the source.
    Only content pairs that may grant (personal_index_granting_clause). With
    ``connector_ids``, only those connectors."""
    stmt = select(
        ConnectorCredentialPair.connector_id, ConnectorCredentialPair.id
    ).where(
        ConnectorCredentialPair.role == CCPairRole.CONTENT,
        personal_index_granting_clause(),
        _window_user_pair_exists(user_id),
    )
    if connector_ids is not None:
        if not connector_ids:
            return {}
        stmt = stmt.where(ConnectorCredentialPair.connector_id.in_(list(connector_ids)))
    return dict(db_session.execute(stmt).tuples().all())


def get_connectors_for_recheck(
    db_session: Session, connector_ids: Collection[int]
) -> dict[int, Connector]:
    """The connectors of the check targets, to build their re-check
    connectors and name them in notices."""
    if not connector_ids:
        return {}
    return {
        connector.id: connector
        for connector in db_session.scalars(
            select(Connector).where(Connector.id.in_(list(connector_ids)))
        )
    }
