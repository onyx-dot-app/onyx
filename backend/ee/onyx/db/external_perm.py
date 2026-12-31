from collections.abc import Collection, Mapping, Sequence
from typing import Any
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import (
    ColumnElement,
    any_,
    cast,
    delete,
    literal_column,
    or_,
    select,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session
from sqlalchemy.types import UserDefinedType

from onyx.access.utils import build_ext_group_name_for_onyx, resolve_email_aliases
from onyx.configs.constants import DocumentSource
from onyx.db.connector_credential_pair import get_connector_credential_pair_from_id
from onyx.db.document import mark_documents_for_sync__no_commit
from onyx.db.models import (
    ConnectorCredentialPair,
    Document,
    DocumentByConnectorCredentialPair,
    HierarchyNode,
    HierarchyNodeByConnectorCredentialPair,
    PublicExternalUserGroup,
    User,
    User__ExternalUserGroupId,
)
from onyx.db.permission_sync_attempt import (
    lock_external_group_sync_attempt_if_owned,
)
from onyx.db.users import batch_add_ext_perm_user_if_not_exists, get_user_by_email
from onyx.utils.logger import setup_logger

logger = setup_logger()


class ExternalUserGroup(BaseModel):
    id: str
    user_emails: list[str]
    # `True` for cases like a Folder in Google Drive that give domain-wide
    # or "Anyone with link" access to all files in the folder.
    # if this is set, `user_emails` don't really matter.
    # When this is `True`, this `ExternalUserGroup` object doesn't really represent
    # an actual "group" in the source.
    gives_anyone_access: bool = False

    def with_email_aliases(self, aliases: Mapping[str, str]) -> "ExternalUserGroup":
        if not aliases:
            return self
        return self.model_copy(
            update={
                "user_emails": sorted(resolve_email_aliases(self.user_emails, aliases))
            }
        )


def delete_user__ext_group_for_user__no_commit(
    db_session: Session,
    user_id: UUID,
) -> None:
    db_session.execute(
        delete(User__ExternalUserGroupId).where(
            User__ExternalUserGroupId.user_id == user_id
        )
    )


def delete_user__ext_group_for_cc_pair__no_commit(
    db_session: Session,
    cc_pair_id: int,
) -> None:
    db_session.execute(
        delete(User__ExternalUserGroupId).where(
            User__ExternalUserGroupId.cc_pair_id == cc_pair_id
        )
    )


def delete_public_external_group_for_cc_pair__no_commit(
    db_session: Session,
    cc_pair_id: int,
) -> None:
    db_session.execute(
        delete(PublicExternalUserGroup).where(
            PublicExternalUserGroup.cc_pair_id == cc_pair_id
        )
    )


# Each statement writes or deletes at most this many rows, and each fetch of a
# server-side cursor reads at most this many, so that it stays far under a
# statement_timeout on the role.
_UPSERT_BATCH_SIZE = 5000
_DELETE_BATCH_SIZE = 5000
_READ_BATCH_SIZE = 5000


def _mark_group_documents_for_sync__no_commit(
    db_session: Session,
    cc_pair_id: int,
    external_group_ids: Collection[str],
) -> None:
    """Marks the cc-pair's indexed documents that grant access to these groups
    as modified. A group's public flag is part of each document's index access,
    and a document permission sync sees no change when only the group changed."""
    if not external_group_ids:
        return
    cc_pair = get_connector_credential_pair_from_id(db_session, cc_pair_id)
    if cc_pair is None:
        return
    # Two rules keep the planner on ix_document_external_user_group_ids, and not
    # on a read of every document. One group per lookup, because for many groups
    # it expects many matches. And the pair's ids as values, because a join with
    # connector_credential_pair, which is often too small to have statistics,
    # makes it expect that the pair has almost no documents.
    for external_group_id in external_group_ids:
        mark_documents_for_sync__no_commit(
            db_session,
            select(Document.id)
            .join(
                DocumentByConnectorCredentialPair,
                DocumentByConnectorCredentialPair.id == Document.id,
            )
            .where(
                DocumentByConnectorCredentialPair.connector_id == cc_pair.connector_id,
                DocumentByConnectorCredentialPair.credential_id
                == cc_pair.credential_id,
                Document.chunk_count.is_not(None),
                Document.external_user_group_ids.overlap([external_group_id]),
            ),
        )


def upsert_external_groups(
    db_session: Session,
    cc_pair_id: int,
    external_groups: list[ExternalUserGroup],
    source: DocumentSource,
    attempt_id: int,
) -> None:
    """Inserts or updates the rows of these groups, and records attempt_id as
    the attempt that confirmed them. The write happens only while that group
    sync attempt is IN_PROGRESS (see lock_external_group_sync_attempt_if_owned).
    Same for PublicExternalUserGroup."""
    if not external_groups:
        return

    all_group_member_emails: set[str] = set()
    for external_group in external_groups:
        all_group_member_emails.update(external_group.user_emails)

    # Batch add users if they don't exist and get their ids
    all_group_members: list[User] = batch_add_ext_perm_user_if_not_exists(
        db_session=db_session,
        emails=list(all_group_member_emails),
    )

    email_id_map = {user.email.lower(): user.id for user in all_group_members}

    # After the user insert, which commits, so the lock covers the group writes
    lock_external_group_sync_attempt_if_owned(attempt_id, db_session)

    user_group_mappings: list[dict] = []
    public_group_mappings: list[dict] = []

    for external_group in external_groups:
        external_group_id = build_ext_group_name_for_onyx(
            ext_group_name=external_group.id,
            source=source,
        )

        for user_email in external_group.user_emails:
            user_id = email_id_map.get(user_email.lower())
            if user_id is None:
                logger.warning(
                    "User in group %s with email %s not found",
                    external_group.id,
                    user_email,
                )
                continue

            user_group_mappings.append(
                {
                    "user_id": user_id,
                    "external_user_group_id": external_group_id,
                    "cc_pair_id": cc_pair_id,
                    "last_seen_attempt_id": attempt_id,
                }
            )

        if external_group.gives_anyone_access:
            public_group_mappings.append(
                {
                    "external_user_group_id": external_group_id,
                    "cc_pair_id": cc_pair_id,
                    "last_seen_attempt_id": attempt_id,
                }
            )

    # Deduplicate to avoid "ON CONFLICT DO UPDATE command cannot affect row
    # a second time" when duplicate emails or overlapping groups produce
    # identical (user_id, external_user_group_id, cc_pair_id) tuples.
    user_group_mappings_deduped = list(
        {
            (m["user_id"], m["external_user_group_id"], m["cc_pair_id"]): m
            for m in user_group_mappings
        }.values()
    )

    for i in range(0, len(user_group_mappings_deduped), _UPSERT_BATCH_SIZE):
        chunk = user_group_mappings_deduped[i : i + _UPSERT_BATCH_SIZE]
        stmt = pg_insert(User__ExternalUserGroupId).values(chunk)
        stmt = stmt.on_conflict_do_update(
            index_elements=["user_id", "external_user_group_id", "cc_pair_id"],
            set_={"last_seen_attempt_id": attempt_id},
        )
        db_session.execute(stmt)

    public_group_mappings_deduped = list(
        {
            (m["external_user_group_id"], m["cc_pair_id"]): m
            for m in public_group_mappings
        }.values()
    )

    public_group_ids = {m["external_user_group_id"] for m in public_group_mappings}
    already_public_group_ids = set(
        db_session.scalars(
            select(PublicExternalUserGroup.external_user_group_id).where(
                PublicExternalUserGroup.cc_pair_id == cc_pair_id,
                PublicExternalUserGroup.external_user_group_id.in_(public_group_ids),
            )
        ).all()
    )
    _mark_group_documents_for_sync__no_commit(
        db_session, cc_pair_id, public_group_ids - already_public_group_ids
    )

    for i in range(0, len(public_group_mappings_deduped), _UPSERT_BATCH_SIZE):
        chunk = public_group_mappings_deduped[i : i + _UPSERT_BATCH_SIZE]
        stmt = pg_insert(PublicExternalUserGroup).values(chunk)
        stmt = stmt.on_conflict_do_update(
            index_elements=["external_user_group_id", "cc_pair_id"],
            set_={"last_seen_attempt_id": attempt_id},
        )
        db_session.execute(stmt)

    db_session.commit()


def _unconfirmed(
    model: type[User__ExternalUserGroupId] | type[PublicExternalUserGroup],
    attempt_id: int,
) -> tuple[ColumnElement[bool], ColumnElement[bool]]:
    """The two kinds of rows that attempt_id did not confirm. Use one per
    statement: each is a range of the (cc_pair_id, last_seen_attempt_id) index,
    but Postgres can read every row of the cc-pair for an OR of them."""
    return (
        model.last_seen_attempt_id.is_(None),
        model.last_seen_attempt_id < attempt_id,
    )


class _TID(UserDefinedType[str]):
    """The type of ctid, the physical address of a row version."""

    cache_ok = True

    def get_col_spec(self, **kw: Any) -> str:  # noqa: ARG002
        return "tid"


def _delete_user_group_batch__no_commit(
    db_session: Session,
    cc_pair_id: int,
    condition: ColumnElement[bool],
) -> int:
    """Deletes up to _DELETE_BATCH_SIZE of the cc-pair's rows that match the
    condition, and returns how many.

    The select and the delete are two statements for two reasons. A delete with
    the select as a subquery can run it again for each row of the cc-pair, when
    the table statistics are older than the sync's own writes. And the row
    locks keep each ctid valid until the delete: a row that a concurrent email
    merge rewrites is read again, not skipped."""
    ctid = literal_column("ctid", _TID)
    batch = db_session.scalars(
        select(ctid)
        .select_from(User__ExternalUserGroupId)
        .where(User__ExternalUserGroupId.cc_pair_id == cc_pair_id, condition)
        .limit(_DELETE_BATCH_SIZE)
        .with_for_update()
    ).all()
    if batch:
        db_session.execute(
            delete(User__ExternalUserGroupId)
            .where(ctid == any_(cast(batch, ARRAY(_TID))))
            .execution_options(synchronize_session=False)
        )
    return len(batch)


def remove_unconfirmed_external_groups(
    db_session: Session,
    cc_pair_id: int,
    attempt_id: int,
) -> None:
    """Deletes the cc-pair's rows that attempt_id did not confirm. Call it only
    after the attempt read every group: a row it did not confirm is then a
    membership the source no longer has. Commits after each batch, and deletes
    only while the attempt is IN_PROGRESS."""
    for condition in _unconfirmed(User__ExternalUserGroupId, attempt_id):
        deleted = _DELETE_BATCH_SIZE
        while deleted == _DELETE_BATCH_SIZE:
            lock_external_group_sync_attempt_if_owned(attempt_id, db_session)
            deleted = _delete_user_group_batch__no_commit(
                db_session, cc_pair_id, condition
            )
            db_session.commit()

    # One row per public group, so one statement is small enough.
    lock_external_group_sync_attempt_if_owned(attempt_id, db_session)
    no_longer_public_group_ids = db_session.scalars(
        delete(PublicExternalUserGroup)
        .where(
            PublicExternalUserGroup.cc_pair_id == cc_pair_id,
            or_(*_unconfirmed(PublicExternalUserGroup, attempt_id)),
        )
        .returning(PublicExternalUserGroup.external_user_group_id)
    ).all()
    _mark_group_documents_for_sync__no_commit(
        db_session, cc_pair_id, no_longer_public_group_ids
    )
    db_session.commit()


def fetch_external_groups_for_user(
    db_session: Session,
    user_id: UUID,
) -> Sequence[User__ExternalUserGroupId]:
    return db_session.scalars(
        select(User__ExternalUserGroupId).where(
            User__ExternalUserGroupId.user_id == user_id
        )
    ).all()


def fetch_external_groups_for_user_email_and_group_ids(
    db_session: Session,
    user_email: str,
    group_ids: list[str],
) -> list[User__ExternalUserGroupId]:
    user = get_user_by_email(db_session=db_session, email=user_email)
    if user is None:
        return []
    user_id = user.id
    user_ext_groups = db_session.scalars(
        select(User__ExternalUserGroupId).where(
            User__ExternalUserGroupId.user_id == user_id,
            User__ExternalUserGroupId.external_user_group_id.in_(group_ids),
        )
    ).all()
    return list(user_ext_groups)


def fetch_public_external_group_ids(
    db_session: Session,
) -> list[str]:
    return list(
        db_session.scalars(select(PublicExternalUserGroup.external_user_group_id)).all()
    )


def fetch_referenced_external_group_ids_for_cc_pair(
    db_session: Session,
    cc_pair: ConnectorCredentialPair,
    group_id_prefix: str,
) -> set[str]:
    """The stored group ids that start with ``group_id_prefix`` and that a
    document or hierarchy node of the cc-pair grants access to."""
    document_group_ids = (
        select(Document.external_user_group_ids)
        .join(
            DocumentByConnectorCredentialPair,
            DocumentByConnectorCredentialPair.id == Document.id,
        )
        .where(
            DocumentByConnectorCredentialPair.connector_id == cc_pair.connector_id,
            DocumentByConnectorCredentialPair.credential_id == cc_pair.credential_id,
        )
    )
    node_group_ids = (
        select(HierarchyNode.external_user_group_ids)
        .join(
            HierarchyNodeByConnectorCredentialPair,
            HierarchyNodeByConnectorCredentialPair.hierarchy_node_id
            == HierarchyNode.id,
        )
        .where(
            HierarchyNodeByConnectorCredentialPair.connector_id == cc_pair.connector_id,
            HierarchyNodeByConnectorCredentialPair.credential_id
            == cc_pair.credential_id,
        )
    )
    # The prefix and the duplicates are handled here, not in SQL: a fetch would
    # then read many documents to return few rows.
    return {
        group_id
        for stmt in (document_group_ids, node_group_ids)
        for group_ids in db_session.scalars(
            stmt.execution_options(yield_per=_READ_BATCH_SIZE)
        )
        for group_id in group_ids or []
        if group_id.startswith(group_id_prefix)
    }
