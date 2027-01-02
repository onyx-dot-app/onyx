from collections.abc import Collection, Sequence
from typing import cast
from uuid import UUID

from sqlalchemy import Select, and_, delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, aliased, joinedload, selectinload

from onyx.auth.permissions import has_global_permission
from onyx.configs.app_configs import DISABLE_VECTOR_DB
from onyx.db.connector import fetch_template
from onyx.db.connector_credential_pair import (
    get_cc_pair_groups_for_ids,
    get_connector_credential_pairs,
)
from onyx.db.enums import (
    AccessType,
    CCPairRole,
    ConnectorCredentialPairStatus,
    PairingMode,
    Permission,
)
from onyx.db.federated import create_federated_connector_document_set_mapping__no_commit
from onyx.db.models import (
    Connector,
    ConnectorCredentialPair,
    Credential,
    Document,
    DocumentByConnectorCredentialPair,
    DocumentSet__Connector,
    DocumentSet__ConnectorCredentialPair,
    DocumentSet__UserGroup,
    FederatedConnector__DocumentSet,
    User,
    User__UserGroup,
)
from onyx.db.models import DocumentSet as DocumentSetDBModel
from onyx.db.permissions import SKIP_USER_PERMISSIONS
from onyx.db.scoped_permissions import (
    scoped_group_ids_subquery,
    within_managed_scope_clause,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.document_set.models import (
    DocumentSetCreationRequest,
    DocumentSetUpdateRequest,
    FederatedConnectorConfig,
)
from onyx.utils.logger import setup_logger
from onyx.utils.variable_functionality import fetch_versioned_implementation

logger = setup_logger()

# Loader options under a DocumentSet. Each pair comes with its connector (and
# credential) in one statement, so a pair deleted between two statements cannot
# leave a pair without its connector.
_DOCUMENT_SET_MEMBER_LOADS = (
    selectinload(DocumentSetDBModel.users).options(*SKIP_USER_PERMISSIONS),
    selectinload(DocumentSetDBModel.groups),
    selectinload(DocumentSetDBModel.federated_connectors).joinedload(
        FederatedConnector__DocumentSet.federated_connector, innerjoin=True
    ),
)
# For DocumentSet.from_model.
DOCUMENT_SET_SNAPSHOT_LOADS = (
    selectinload(DocumentSetDBModel.connector_credential_pairs).options(
        joinedload(ConnectorCredentialPair.connector, innerjoin=True),
        joinedload(ConnectorCredentialPair.credential, innerjoin=True).joinedload(
            Credential.user
        ),
    ),
    *_DOCUMENT_SET_MEMBER_LOADS,
)
# For DocumentSetSummary.from_model, which reads only each connector's source.
DOCUMENT_SET_SUMMARY_LOADS = (
    selectinload(DocumentSetDBModel.connector_credential_pairs)
    .joinedload(ConnectorCredentialPair.connector, innerjoin=True)
    .load_only(Connector.id, Connector.source),
    *_DOCUMENT_SET_MEMBER_LOADS,
)


def _add_user_filters(stmt: Select, user: User, get_editable: bool = True) -> Select:
    if has_global_permission(user, Permission.MANAGE_DOCUMENT_SETS):
        return stmt
    # Read mirror of GATE 2 for a scoped manager: PRIVATE doc sets whose every
    # group is managed. Non-managers get an empty subquery, so it fails closed
    # like the prior sa_false().
    if get_editable:
        # no managed scope matches a groupless set, stranding its creator; all three
        # conditions matter — creator alone survives publishing and re-grouping
        owns_groupless_set = and_(
            DocumentSetDBModel.user_id == user.id,
            DocumentSetDBModel.is_public.is_(False),
            ~(
                select(DocumentSet__UserGroup.document_set_id)
                .where(DocumentSet__UserGroup.document_set_id == DocumentSetDBModel.id)
                .exists()
            ),
        )
        return stmt.where(
            or_(
                within_managed_scope_clause(
                    resource_id_col=DocumentSetDBModel.id,
                    junction_resource_col=DocumentSet__UserGroup.document_set_id,
                    junction_group_col=DocumentSet__UserGroup.user_group_id,
                    non_public_clause=DocumentSetDBModel.is_public.is_(False),
                    managed_subq=scoped_group_ids_subquery(user),
                ),
                owns_groupless_set,
            )
        )
    if has_global_permission(user, Permission.READ_DOCUMENT_SETS):
        return stmt

    # Otherwise: public document sets, plus those owned by groups the user
    # is a member of (so a user can use a private group-owned document set
    # they have access to via group membership in chat / search).
    user_group_ids = select(User__UserGroup.user_group_id).where(
        User__UserGroup.user_id == user.id
    )
    accessible_via_group = select(DocumentSet__UserGroup.document_set_id).where(
        DocumentSet__UserGroup.user_group_id.in_(user_group_ids)
    )
    return stmt.where(
        or_(
            DocumentSetDBModel.is_public.is_(True),
            DocumentSetDBModel.id.in_(accessible_via_group),
        )
    )


def _delete_document_set_cc_pairs__no_commit(
    db_session: Session, document_set_id: int, is_current: bool | None = None
) -> None:
    """NOTE: does not commit transaction, this must be done by the caller"""
    stmt = delete(DocumentSet__ConnectorCredentialPair).where(
        DocumentSet__ConnectorCredentialPair.document_set_id == document_set_id
    )
    if is_current is not None:
        stmt = stmt.where(DocumentSet__ConnectorCredentialPair.is_current == is_current)
    db_session.execute(stmt)


def _mark_document_set_cc_pairs_as_outdated__no_commit(
    db_session: Session, document_set_id: int
) -> None:
    """NOTE: does not commit transaction, this must be done by the caller"""
    stmt = select(DocumentSet__ConnectorCredentialPair).where(
        DocumentSet__ConnectorCredentialPair.document_set_id == document_set_id
    )
    for row in db_session.scalars(stmt):
        row.is_current = False


def delete_document_set_privacy__no_commit(
    document_set_id: int, db_session: Session
) -> None:
    """No private document sets in Onyx MIT"""


def get_document_set_by_id_for_user(
    db_session: Session,
    document_set_id: int,
    user: User,
    get_editable: bool = True,
) -> DocumentSetDBModel | None:
    stmt = select(DocumentSetDBModel).distinct()
    stmt = stmt.where(DocumentSetDBModel.id == document_set_id)
    stmt = _add_user_filters(stmt=stmt, user=user, get_editable=get_editable)
    return db_session.scalar(stmt)


def get_group_ids_for_document_set(
    db_session: Session, document_set_id: int
) -> set[int]:
    """Current groups on a document set — the ``current_group_ids`` for GATE 2."""
    return set(
        db_session.scalars(
            select(DocumentSet__UserGroup.user_group_id).where(
                DocumentSet__UserGroup.document_set_id == document_set_id
            )
        ).all()
    )


def user_owns_groupless_document_set(
    document_set: DocumentSetDBModel, user: User
) -> bool:
    """Whether a set is shared with nobody but its creator.

    Matches the creator fallback in _add_user_filters. The delete gate and the delete
    affordance both read this, so keep it the only definition — they must not drift.
    """
    return (
        document_set.user_id == user.id
        and not document_set.is_public
        and not document_set.groups
    )


def get_group_ids_for_document_sets(
    db_session: Session, document_set_ids: list[int]
) -> dict[int, set[int]]:
    """Batched ``get_group_ids_for_document_set``; every requested id gets an entry."""
    groups_by_document_set: dict[int, set[int]] = {
        document_set_id: set() for document_set_id in document_set_ids
    }
    if not document_set_ids:
        return groups_by_document_set
    rows = db_session.execute(
        select(
            DocumentSet__UserGroup.document_set_id,
            DocumentSet__UserGroup.user_group_id,
        ).where(DocumentSet__UserGroup.document_set_id.in_(document_set_ids))
    )
    for document_set_id, user_group_id in rows:
        groups_by_document_set[document_set_id].add(user_group_id)
    return groups_by_document_set


def get_document_set_by_id(
    db_session: Session,
    document_set_id: int,
    prefetch_relationships: bool = False,
    for_update: bool = False,
) -> DocumentSetDBModel | None:
    stmt = select(DocumentSetDBModel)
    if prefetch_relationships:
        stmt = stmt.options(
            selectinload(DocumentSetDBModel.connector_credential_pairs),
            selectinload(DocumentSetDBModel.federated_connectors),
        )
    stmt = stmt.where(DocumentSetDBModel.id == document_set_id)
    if for_update:
        # Lock the row so a scoped-manager GATE-2 check and its write serialize with a
        # concurrent admin edit. No DISTINCT — Postgres forbids it with FOR UPDATE.
        stmt = stmt.execution_options(populate_existing=True).with_for_update()
    else:
        stmt = stmt.distinct()
    return db_session.scalar(stmt)


def get_document_sets_by_name(
    db_session: Session, document_set_names: list[str]
) -> Sequence[DocumentSetDBModel]:
    return db_session.scalars(
        select(DocumentSetDBModel).where(
            DocumentSetDBModel.name.in_(document_set_names)
        )
    ).all()


def filter_document_set_names_by_user_access(
    db_session: Session,
    document_set_names: list[str],
    user: User,
) -> set[str]:
    """Return the subset of ``document_set_names`` the user has view access to.

    Names that don't match an existing document set are omitted from the result.
    """
    if not document_set_names:
        return set()
    stmt = select(DocumentSetDBModel.name).where(
        DocumentSetDBModel.name.in_(document_set_names)
    )
    stmt = _add_user_filters(stmt, user, get_editable=False)
    return set(db_session.scalars(stmt).all())


def require_document_set_access(
    db_session: Session, document_set_names: list[str] | None, user: User | None
) -> None:
    """Reject document-set names the user cannot view.

    Anonymous users are scoped to public documents elsewhere, so they are not
    checked here.
    """
    if not document_set_names or user is None or user.is_anonymous:
        return
    accessible = filter_document_set_names_by_user_access(
        db_session=db_session, document_set_names=document_set_names, user=user
    )
    unauthorized = sorted(set(document_set_names) - set(accessible))
    if unauthorized:
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            f"User does not have access to document sets: {unauthorized}",
        )


def filter_document_set_ids_by_user_access(
    db_session: Session,
    document_set_ids: list[int],
    user: User,
) -> set[int]:
    """Return the subset of ``document_set_ids`` the user has view access to."""
    if not document_set_ids:
        return set()
    stmt = select(DocumentSetDBModel.id).where(
        DocumentSetDBModel.id.in_(document_set_ids)
    )
    stmt = _add_user_filters(stmt, user, get_editable=False)
    return set(db_session.scalars(stmt).all())


def get_document_sets_by_ids(
    db_session: Session,
    document_set_ids: list[int],
    for_update: bool = False,
) -> Sequence[DocumentSetDBModel]:
    if not document_set_ids:
        return []
    stmt = select(DocumentSetDBModel).where(DocumentSetDBModel.id.in_(document_set_ids))
    if for_update:
        stmt = (
            stmt.order_by(DocumentSetDBModel.id)
            .execution_options(populate_existing=True)
            .with_for_update(key_share=True)
        )
    return db_session.scalars(stmt).all()


def make_doc_set_private(
    document_set_id: int,  # noqa: ARG001
    user_ids: list[UUID] | None,
    group_ids: list[int] | None,
    db_session: Session,  # noqa: ARG001
) -> None:
    # May cause error if someone switches down to MIT from EE
    if user_ids or group_ids:
        raise NotImplementedError("Onyx MIT does not support private Document Sets")


def check_if_cc_pairs_are_owned_by_groups(
    db_session: Session,
    cc_pair_ids: list[int],
    group_ids: list[int],
) -> None:
    """
    This function checks if the CC pairs are owned by the specified groups or public.
    If not, it raises a ValueError.
    """
    group_cc_pair_relationships = get_cc_pair_groups_for_ids(
        db_session=db_session,
        cc_pair_ids=cc_pair_ids,
    )

    # is_current only: a detached cc_pair keeps a stale row until the index sync deletes
    # it, and counting those would admit a set whose connector the group just lost.
    group_cc_pair_relationships_set = {
        (relationship.cc_pair_id, relationship.user_group_id)
        for relationship in group_cc_pair_relationships
        if relationship.is_current
    }

    missing_cc_pair_ids = []
    for cc_pair_id in cc_pair_ids:
        for group_id in group_ids:
            if (cc_pair_id, group_id) not in group_cc_pair_relationships_set:
                missing_cc_pair_ids.append(cc_pair_id)
                break

    if missing_cc_pair_ids:
        cc_pairs = get_connector_credential_pairs(
            db_session=db_session,
            ids=missing_cc_pair_ids,
        )
        for cc_pair in cc_pairs:
            # A personal index user pair grants only its own user, so a group
            # gets nothing more from it than its members already have.
            if cc_pair.role == CCPairRole.USER:
                continue
            if cc_pair.access_type in (AccessType.PRIVATE, AccessType.PERSONAL):
                raise ValueError(
                    f"Connector Credential Pair with ID: '{cc_pair.id}' is not owned by the specified groups"
                )


def _check_federated_connectors_are_distinct(
    federated_connectors: list[FederatedConnectorConfig],
) -> None:
    """The junction is unique on (federated_connector_id, document_set_id), so a
    repeated id would fail the insert partway through the write."""
    ids = [fc.federated_connector_id for fc in federated_connectors]
    if len(ids) != len(set(ids)):
        raise ValueError("A federated connector can only be attached once")


def _document_set_pair_ids(
    db_session: Session, cc_pair_ids: list[int], template_connector_ids: list[int]
) -> list[int]:
    """The pairs a document set holds: the requested pairs and every live user
    pair of the requested personal index templates. A user pair joins only
    through its template, so a requested user pair must be the pair of a
    requested template.

    Raises:
        ValueError: A template ID is not a template, or an admin deleted it;
            or a requested user pair's template is not requested.
    """
    template_ids = sorted(set(template_connector_ids))
    if template_ids:
        # FOR SHARE: a connect holds the template row FOR UPDATE until its new
        # pair has joined the linked sets, so the pair list read below has it.
        found = set(
            db_session.scalars(
                select(Connector.id)
                .where(
                    Connector.id.in_(template_ids),
                    Connector.pairing_mode == PairingMode.PER_USER,
                    Connector.deleting_at.is_(None),
                )
                .order_by(Connector.id)
                .with_for_update(read=True)
            )
        )
        missing = [
            connector_id for connector_id in template_ids if connector_id not in found
        ]
        if missing:
            raise ValueError(f"Connectors {missing} are not personal index templates")
    requested_user_pairs = db_session.execute(
        select(
            ConnectorCredentialPair.id,
            ConnectorCredentialPair.connector_id,
            ConnectorCredentialPair.status,
        ).where(
            ConnectorCredentialPair.id.in_(cc_pair_ids),
            ConnectorCredentialPair.role == CCPairRole.USER,
        )
    ).all()
    stray = [
        cc_pair_id
        for cc_pair_id, connector_id, _status in requested_user_pairs
        if connector_id not in template_ids
    ]
    if stray:
        raise ValueError(
            f"Connector credential pairs {sorted(stray)} are personal index user "
            "pairs. Add their template to the document set instead."
        )
    deleting = [
        cc_pair_id
        for cc_pair_id, _connector_id, status in requested_user_pairs
        if status == ConnectorCredentialPairStatus.DELETING
    ]
    if deleting:
        raise ValueError(
            f"Connector credential pairs {sorted(deleting)} are personal index user "
            "pairs that are being deleted."
        )
    child_pair_ids = (
        db_session.scalars(
            select(ConnectorCredentialPair.id).where(
                ConnectorCredentialPair.connector_id.in_(template_ids),
                ConnectorCredentialPair.role == CCPairRole.USER,
                ConnectorCredentialPair.status
                != ConnectorCredentialPairStatus.DELETING,
            )
        ).all()
        if template_ids
        else []
    )
    return sorted(set(cc_pair_ids) | set(child_pair_ids))


def fetch_document_set_template_ids(
    db_session: Session, document_set_id: int
) -> list[int]:
    """The personal index templates the document set links."""
    return sorted(
        db_session.scalars(
            select(DocumentSet__Connector.connector_id).where(
                DocumentSet__Connector.document_set_id == document_set_id
            )
        ).all()
    )


_TEMPLATE_LOCK_ROUNDS = 5


def _template_document_set_ids(db_session: Session, connector_id: int) -> set[int]:
    return set(
        db_session.scalars(
            select(DocumentSet__Connector.document_set_id).where(
                DocumentSet__Connector.connector_id == connector_id
            )
        )
    )


class TemplateDocumentSetsChangedError(Exception):
    """Document set edits linked the template in each locking round."""


def lock_template_after_its_document_sets__no_commit(
    db_session: Session, connector_id: int
) -> tuple[Connector | None, list[int]]:
    """Locks the document sets that link the template, in id order, then the
    template row. A document set edit locks in this order (the set, then the
    templates that it links), so a template delete, a connect and a pair
    deletion cannot deadlock with it.

    An edit can link a new set between the read of the sets and the template
    lock. Locking that set while the template lock is held is the other
    order. So each round locks inside a savepoint, and a round that finds a
    new set rolls back to the savepoint, which releases its locks, and
    starts again with the new set. Returns the template (None when it does
    not exist) and the ids of the locked sets.

    Raises:
        TemplateDocumentSetsChangedError: Edits linked a new set in every
            round.
    """
    set_ids: set[int] = set()
    for _ in range(_TEMPLATE_LOCK_ROUNDS):
        set_ids |= _template_document_set_ids(db_session, connector_id)
        savepoint = db_session.begin_nested()
        get_document_sets_by_ids(db_session, sorted(set_ids), for_update=True)
        template = fetch_template(db_session, connector_id, for_update=True)
        linked = _template_document_set_ids(db_session, connector_id)
        if linked <= set_ids:
            savepoint.commit()
            return template, sorted(linked)
        savepoint.rollback()
    raise TemplateDocumentSetsChangedError(
        f"Document sets that link template {connector_id} changed during "
        "the request. Try again."
    )


def mark_template_document_sets_dirty__no_commit(
    db_session: Session, connector_ids: Collection[int]
) -> None:
    """Call before a template row is deleted: its document set links cascade
    with it. The next sync of each set that linked it deletes a set with no
    pair and no template left. Locks the sets in id order."""
    if DISABLE_VECTOR_DB or not connector_ids:
        return
    document_set_ids = sorted(
        set(
            db_session.scalars(
                select(DocumentSet__Connector.document_set_id).where(
                    DocumentSet__Connector.connector_id.in_(list(connector_ids))
                )
            )
        )
    )
    for document_set in get_document_sets_by_ids(
        db_session, document_set_ids, for_update=True
    ):
        document_set.is_up_to_date = False


def _replace_document_set_templates__no_commit(
    db_session: Session, document_set_id: int, template_connector_ids: list[int]
) -> None:
    """Template links have no index state of their own (the user pairs carry
    it), so they are replaced at once and every row is current."""
    db_session.execute(
        delete(DocumentSet__Connector).where(
            DocumentSet__Connector.document_set_id == document_set_id
        )
    )
    db_session.add_all(
        DocumentSet__Connector(
            document_set_id=document_set_id, connector_id=connector_id, is_current=True
        )
        for connector_id in sorted(set(template_connector_ids))
    )


def add_user_pair_to_template_document_sets__no_commit(
    db_session: Session, connector_id: int, cc_pair_id: int
) -> list[int]:
    """Adds a new user pair to every document set that links its template,
    and marks those sets not up to date. Returns the document set IDs."""
    document_set_ids = list(
        db_session.scalars(
            select(DocumentSet__Connector.document_set_id)
            .where(
                DocumentSet__Connector.connector_id == connector_id,
                DocumentSet__Connector.is_current.is_(True),
            )
            .order_by(DocumentSet__Connector.document_set_id)
        )
    )
    if not document_set_ids:
        return []
    db_session.execute(
        pg_insert(DocumentSet__ConnectorCredentialPair)
        .values(
            [
                {
                    "document_set_id": document_set_id,
                    "connector_credential_pair_id": cc_pair_id,
                    "is_current": True,
                }
                for document_set_id in document_set_ids
            ]
        )
        .on_conflict_do_nothing()
    )
    if not DISABLE_VECTOR_DB:
        for document_set in get_document_sets_by_ids(
            db_session, document_set_ids, for_update=True
        ):
            document_set.is_up_to_date = False
    return document_set_ids


def insert_document_set(
    document_set_creation_request: DocumentSetCreationRequest,
    user_id: UUID | None,
    db_session: Session,
) -> tuple[DocumentSetDBModel, list[DocumentSet__ConnectorCredentialPair]]:
    if (
        not document_set_creation_request.cc_pair_ids
        and not document_set_creation_request.template_connector_ids
        and not document_set_creation_request.federated_connectors
    ):
        raise ValueError("Cannot create a document set with no connectors")

    _check_federated_connectors_are_distinct(
        document_set_creation_request.federated_connectors
    )
    cc_pair_ids = _document_set_pair_ids(
        db_session,
        document_set_creation_request.cc_pair_ids,
        document_set_creation_request.template_connector_ids,
    )

    if not document_set_creation_request.is_public:
        check_if_cc_pairs_are_owned_by_groups(
            db_session=db_session,
            cc_pair_ids=cc_pair_ids,
            group_ids=document_set_creation_request.groups or [],
        )

    new_document_set_row: DocumentSetDBModel
    ds_cc_pairs: list[DocumentSet__ConnectorCredentialPair]
    try:
        new_document_set_row = DocumentSetDBModel(
            name=document_set_creation_request.name,
            description=document_set_creation_request.description,
            user_id=user_id,
            is_public=document_set_creation_request.is_public,
            is_up_to_date=DISABLE_VECTOR_DB,
            time_last_modified_by_user=func.now(),
        )
        db_session.add(new_document_set_row)
        db_session.flush()  # ensure the new document set gets assigned an ID

        ds_cc_pairs = [
            DocumentSet__ConnectorCredentialPair(
                document_set_id=new_document_set_row.id,
                connector_credential_pair_id=cc_pair_id,
                is_current=True,
            )
            for cc_pair_id in cc_pair_ids
        ]
        db_session.add_all(ds_cc_pairs)
        _replace_document_set_templates__no_commit(
            db_session,
            new_document_set_row.id,
            document_set_creation_request.template_connector_ids,
        )

        for fc_config in document_set_creation_request.federated_connectors:
            create_federated_connector_document_set_mapping__no_commit(
                db_session=db_session,
                federated_connector_id=fc_config.federated_connector_id,
                document_set_id=new_document_set_row.id,
                entities=fc_config.entities,
            )

        versioned_private_doc_set_fn = fetch_versioned_implementation(
            "onyx.db.document_set", "make_doc_set_private"
        )

        versioned_private_doc_set_fn(
            document_set_id=new_document_set_row.id,
            user_ids=document_set_creation_request.users,
            group_ids=document_set_creation_request.groups,
            db_session=db_session,
        )

        db_session.commit()
    except Exception as e:
        db_session.rollback()
        logger.error("Error creating document set: %s", e)
        raise

    return new_document_set_row, ds_cc_pairs


def update_document_set(
    db_session: Session,
    document_set_update_request: DocumentSetUpdateRequest,
    user: User,
) -> tuple[DocumentSetDBModel, list[DocumentSet__ConnectorCredentialPair]]:
    """If successful, this sets document_set_row.is_up_to_date = False.
    That will be processed via Celery in check_for_vespa_sync_task
    and trigger a long running background sync to the document index.
    """
    # None keeps the links: clients that predate templates do not send them.
    template_connector_ids = (
        document_set_update_request.template_connector_ids
        if document_set_update_request.template_connector_ids is not None
        else fetch_document_set_template_ids(db_session, document_set_update_request.id)
    )
    if (
        not document_set_update_request.cc_pair_ids
        and not template_connector_ids
        and not document_set_update_request.federated_connectors
    ):
        raise ValueError("Cannot update a document set with no connectors")

    _check_federated_connectors_are_distinct(
        document_set_update_request.federated_connectors
    )
    cc_pair_ids = _document_set_pair_ids(
        db_session, document_set_update_request.cc_pair_ids, template_connector_ids
    )

    if not document_set_update_request.is_public:
        check_if_cc_pairs_are_owned_by_groups(
            db_session=db_session,
            cc_pair_ids=cc_pair_ids,
            group_ids=document_set_update_request.groups,
        )

    try:
        document_set_row = get_document_set_by_id_for_user(
            db_session=db_session,
            document_set_id=document_set_update_request.id,
            user=user,
            get_editable=True,
        )
        if document_set_row is None:
            raise ValueError(
                f"No document set with ID '{document_set_update_request.id}'"
            )
        if not document_set_row.is_up_to_date:
            raise ValueError(
                "Cannot update document set while it is syncing. Please wait for it to finish syncing, and then try again."
            )

        document_set_row.name = document_set_update_request.name
        document_set_row.description = document_set_update_request.description
        if not DISABLE_VECTOR_DB:
            document_set_row.is_up_to_date = False
        document_set_row.is_public = document_set_update_request.is_public
        document_set_row.time_last_modified_by_user = func.now()
        versioned_private_doc_set_fn = fetch_versioned_implementation(
            "onyx.db.document_set", "make_doc_set_private"
        )

        versioned_private_doc_set_fn(
            document_set_id=document_set_row.id,
            user_ids=document_set_update_request.users,
            group_ids=document_set_update_request.groups,
            db_session=db_session,
        )

        # update the attached CC pairs
        # first, mark all existing CC pairs as not current
        _mark_document_set_cc_pairs_as_outdated__no_commit(
            db_session=db_session, document_set_id=document_set_row.id
        )
        ds_cc_pairs = [
            DocumentSet__ConnectorCredentialPair(
                document_set_id=document_set_update_request.id,
                connector_credential_pair_id=cc_pair_id,
                is_current=True,
            )
            for cc_pair_id in cc_pair_ids
        ]
        db_session.add_all(ds_cc_pairs)
        _replace_document_set_templates__no_commit(
            db_session, document_set_row.id, template_connector_ids
        )

        # Update federated connector mappings
        # Delete existing federated connector mappings for this document set
        delete_stmt = delete(FederatedConnector__DocumentSet).where(
            FederatedConnector__DocumentSet.document_set_id == document_set_row.id
        )
        db_session.execute(delete_stmt)

        for fc_config in document_set_update_request.federated_connectors:
            create_federated_connector_document_set_mapping__no_commit(
                db_session=db_session,
                federated_connector_id=fc_config.federated_connector_id,
                document_set_id=document_set_row.id,
                entities=fc_config.entities,
            )

        db_session.commit()
    except Exception:
        db_session.rollback()
        raise

    return document_set_row, ds_cc_pairs


def mark_document_set_as_synced(document_set_id: int, db_session: Session) -> None:
    stmt = select(DocumentSetDBModel).where(DocumentSetDBModel.id == document_set_id)
    document_set = db_session.scalar(stmt)
    if document_set is None:
        raise ValueError(f"No document set with ID: {document_set_id}")

    document_set.is_up_to_date = True
    # delete outdated relationship table rows
    _delete_document_set_cc_pairs__no_commit(
        db_session=db_session, document_set_id=document_set_id, is_current=False
    )
    db_session.commit()


def delete_document_set(
    document_set_row: DocumentSetDBModel, db_session: Session
) -> None:
    # delete all relationships to CC pairs
    _delete_document_set_cc_pairs__no_commit(
        db_session=db_session, document_set_id=document_set_row.id
    )
    db_session.delete(document_set_row)
    db_session.commit()


def mark_document_set_as_to_be_deleted(
    db_session: Session,
    document_set_id: int,
    user: User,
) -> None:
    """Cleans up all document_set -> cc_pair relationships and marks the document set
    as needing an update. The actual document set row will be deleted by the background
    job which syncs these changes to the document index."""

    try:
        document_set_row = get_document_set_by_id_for_user(
            db_session=db_session,
            document_set_id=document_set_id,
            user=user,
            get_editable=True,
        )
        if document_set_row is None:
            error_msg = f"Document set with ID: '{document_set_id}' does not exist "
            if user is not None:
                error_msg += f"or is not editable by user with email: '{user.email}'"
            raise ValueError(error_msg)
        if not document_set_row.is_up_to_date:
            raise ValueError(
                "Cannot delete document set while it is syncing. Please wait for it to finish syncing, and then try again."
            )

        # delete all relationships to CC pairs
        _delete_document_set_cc_pairs__no_commit(
            db_session=db_session, document_set_id=document_set_id
        )
        # so a user who connects a template later does not join the set
        _replace_document_set_templates__no_commit(db_session, document_set_id, [])

        # delete all federated connector mappings so the cleanup task can fully
        # remove the document set once the document index sync completes
        delete_stmt = delete(FederatedConnector__DocumentSet).where(
            FederatedConnector__DocumentSet.document_set_id == document_set_id
        )
        db_session.execute(delete_stmt)

        # delete all private document set information
        versioned_delete_private_fn = fetch_versioned_implementation(
            "onyx.db.document_set", "delete_document_set_privacy__no_commit"
        )
        versioned_delete_private_fn(
            document_set_id=document_set_id, db_session=db_session
        )

        # mark the row as needing a sync, it will be deleted there since there
        # are no more relationships to cc pairs
        document_set_row.is_up_to_date = False
        db_session.commit()
    except Exception:
        db_session.rollback()
        raise


def delete_document_set_cc_pair_relationship__no_commit(
    connector_id: int, credential_id: int, db_session: Session
) -> int:
    """Deletes all rows from DocumentSet__ConnectorCredentialPair where the
    connector_credential_pair_id matches the given cc_pair_id."""
    delete_stmt = delete(DocumentSet__ConnectorCredentialPair).where(
        and_(
            ConnectorCredentialPair.connector_id == connector_id,
            ConnectorCredentialPair.credential_id == credential_id,
            DocumentSet__ConnectorCredentialPair.connector_credential_pair_id
            == ConnectorCredentialPair.id,
        )
    )
    result = db_session.execute(delete_stmt)
    return result.rowcount  # ty: ignore[unresolved-attribute]


def fetch_document_sets(
    user_id: UUID | None,  # noqa: ARG001
    db_session: Session,
    include_outdated: bool = False,
) -> list[tuple[DocumentSetDBModel, list[ConnectorCredentialPair]]]:
    """Return is a list where each element contains a tuple of:
    1. The document set itself
    2. All CC pairs associated with the document set"""
    stmt = (
        select(DocumentSetDBModel, ConnectorCredentialPair)
        .join(
            DocumentSet__ConnectorCredentialPair,
            DocumentSetDBModel.id
            == DocumentSet__ConnectorCredentialPair.document_set_id,
            isouter=True,  # outer join is needed to also fetch document sets with no cc pairs
        )
        .join(
            ConnectorCredentialPair,
            ConnectorCredentialPair.id
            == DocumentSet__ConnectorCredentialPair.connector_credential_pair_id,
            isouter=True,  # outer join is needed to also fetch document sets with no cc pairs
        )
    )
    if not include_outdated:
        stmt = stmt.where(
            or_(
                DocumentSet__ConnectorCredentialPair.is_current == True,  # noqa: E712
                DocumentSet__ConnectorCredentialPair.is_current.is_(None),
            )
        )

    results = cast(
        list[tuple[DocumentSetDBModel, ConnectorCredentialPair | None]],
        db_session.execute(stmt).all(),
    )

    aggregated_results: dict[
        int, tuple[DocumentSetDBModel, list[ConnectorCredentialPair]]
    ] = {}
    for document_set, cc_pair in results:
        if document_set.id not in aggregated_results:
            aggregated_results[document_set.id] = (
                document_set,
                [cc_pair] if cc_pair else [],
            )
        else:
            if cc_pair:
                aggregated_results[document_set.id][1].append(cc_pair)

    return [
        (document_set, cc_pairs)
        for document_set, cc_pairs in aggregated_results.values()
    ]


def fetch_all_document_sets_for_user(
    db_session: Session,
    user: User,
    get_editable: bool = True,
) -> Sequence[DocumentSetDBModel]:
    stmt = select(DocumentSetDBModel).distinct().options(*DOCUMENT_SET_SUMMARY_LOADS)
    stmt = _add_user_filters(stmt, user, get_editable=get_editable)
    return db_session.scalars(stmt).unique().all()


def construct_document_id_select_by_docset(
    document_set_id: int,
    current_only: bool = True,
) -> Select:
    """This returns a statement that should be executed using
    .yield_per() to minimize overhead. The primary consumers of this function
    are background processing task generators."""

    stmt = (
        select(Document.id)
        .join(
            DocumentByConnectorCredentialPair,
            DocumentByConnectorCredentialPair.id == Document.id,
        )
        .join(
            ConnectorCredentialPair,
            and_(
                ConnectorCredentialPair.connector_id
                == DocumentByConnectorCredentialPair.connector_id,
                ConnectorCredentialPair.credential_id
                == DocumentByConnectorCredentialPair.credential_id,
            ),
        )
        .join(
            DocumentSet__ConnectorCredentialPair,
            DocumentSet__ConnectorCredentialPair.connector_credential_pair_id
            == ConnectorCredentialPair.id,
        )
        .join(
            DocumentSetDBModel,
            DocumentSetDBModel.id
            == DocumentSet__ConnectorCredentialPair.document_set_id,
        )
        .where(DocumentSetDBModel.id == document_set_id)
        .order_by(Document.id)
    )

    if current_only:
        stmt = stmt.where(
            DocumentSet__ConnectorCredentialPair.is_current == True  # noqa: E712
        )

    stmt = stmt.distinct()
    return stmt


def fetch_document_sets_for_document(
    document_id: str,
    db_session: Session,
) -> list[str]:
    """
    Fetches the document set names for a single document ID.

    :param document_id: The ID of the document to fetch sets for.
    :param db_session: The SQLAlchemy session to use for the query.
    :return: A list of document set names, or None if no result is found.
    """
    result = fetch_document_sets_for_documents([document_id], db_session)
    if not result:
        return []
    return result[0][1]


def fetch_document_sets_for_documents(
    document_ids: list[str],
    db_session: Session,
) -> Sequence[tuple[str, list[str]]]:
    """Gives back a list of (document_id, list[document_set_names]) tuples"""

    """Building subqueries"""
    # NOTE: have to build these subqueries first in order to guarantee that we get one
    # returned row for each specified document_id. Basically, we want to do the filters first,
    # then the outer joins.

    # don't include CC pairs that are being deleted
    # NOTE: CC pairs can never go from DELETING to any other state -> it's safe to ignore them
    # as we can assume their document sets are no longer relevant
    valid_cc_pairs_subquery = aliased(
        ConnectorCredentialPair,
        select(ConnectorCredentialPair)
        .where(ConnectorCredentialPair.status != ConnectorCredentialPairStatus.DELETING)  # noqa: E712
        .subquery(),
    )

    valid_document_set__cc_pairs_subquery = aliased(
        DocumentSet__ConnectorCredentialPair,
        select(DocumentSet__ConnectorCredentialPair)
        .where(DocumentSet__ConnectorCredentialPair.is_current == True)  # noqa: E712
        .subquery(),
    )
    """End building subqueries"""

    stmt = (
        select(
            Document.id,
            func.coalesce(
                func.array_remove(func.array_agg(DocumentSetDBModel.name), None), []
            ).label("document_set_names"),
        )
        .outerjoin(
            DocumentByConnectorCredentialPair,
            Document.id == DocumentByConnectorCredentialPair.id,
        )
        .outerjoin(
            valid_cc_pairs_subquery,
            and_(
                DocumentByConnectorCredentialPair.connector_id
                == valid_cc_pairs_subquery.connector_id,
                DocumentByConnectorCredentialPair.credential_id
                == valid_cc_pairs_subquery.credential_id,
            ),
        )
        .outerjoin(
            valid_document_set__cc_pairs_subquery,
            valid_cc_pairs_subquery.id
            == valid_document_set__cc_pairs_subquery.connector_credential_pair_id,
        )
        .outerjoin(
            DocumentSetDBModel,
            DocumentSetDBModel.id
            == valid_document_set__cc_pairs_subquery.document_set_id,
        )
        .where(Document.id.in_(document_ids))
        .group_by(Document.id)
    )
    return db_session.execute(stmt).all()  # ty: ignore[invalid-return-type]


def check_document_sets_are_public(
    db_session: Session,
    document_set_ids: list[int],
) -> bool:
    """Checks if any of the CC-Pairs are Non Public (meaning that some documents in this document
    set is not Public"""
    connector_credential_pair_ids = (
        db_session.query(
            DocumentSet__ConnectorCredentialPair.connector_credential_pair_id
        )
        .filter(
            DocumentSet__ConnectorCredentialPair.document_set_id.in_(document_set_ids)
        )
        .subquery()
    )

    not_public_exists = (
        db_session.query(ConnectorCredentialPair.id)
        .filter(
            ConnectorCredentialPair.id.in_(
                connector_credential_pair_ids  # ty: ignore[invalid-argument-type]
            ),
            ConnectorCredentialPair.access_type != AccessType.PUBLIC,
        )
        .limit(1)
        .first()
        is not None
    )

    return not not_public_exists
