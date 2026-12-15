from collections.abc import Collection, Sequence
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import and_, delete, func, or_, select, union, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from onyx.access.utils import build_ext_group_name_for_onyx
from onyx.configs.constants import DocumentSource
from onyx.db.document import later_last_modified
from onyx.db.enums import AccountType
from onyx.db.models import (
    ConnectorCredentialPair,
    Document,
    DocumentByConnectorCredentialPair,
    HierarchyNode,
    HierarchyNodeByConnectorCredentialPair,
    PublicExternalUserGroup,
    User,
    User__ExternalUserGroupId,
    UserLinkedEmail,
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


def mark_old_external_groups_as_stale(
    db_session: Session,
    cc_pair_id: int,
) -> None:
    db_session.execute(
        update(User__ExternalUserGroupId)
        .where(User__ExternalUserGroupId.cc_pair_id == cc_pair_id)
        .values(stale=True)
    )
    db_session.execute(
        update(PublicExternalUserGroup)
        .where(PublicExternalUserGroup.cc_pair_id == cc_pair_id)
        .values(stale=True)
    )
    # Commit immediately so the transaction closes before potentially long
    # external API calls (e.g. Google Drive folder iteration). Without this,
    # the DB connection sits idle-in-transaction during API calls and gets
    # killed by idle_in_transaction_session_timeout, causing the entire sync
    # to fail and stale cleanup to never run.
    db_session.commit()


_UPSERT_BATCH_SIZE = 5000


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
    cc_pair_document_ids = (
        select(DocumentByConnectorCredentialPair.id)
        .join(
            ConnectorCredentialPair,
            and_(
                DocumentByConnectorCredentialPair.connector_id
                == ConnectorCredentialPair.connector_id,
                DocumentByConnectorCredentialPair.credential_id
                == ConnectorCredentialPair.credential_id,
            ),
        )
        .where(ConnectorCredentialPair.id == cc_pair_id)
    )
    db_session.execute(
        update(Document)
        .where(
            Document.id.in_(cc_pair_document_ids),
            Document.chunk_count.is_not(None),
            Document.external_user_group_ids.overlap(list(external_group_ids)),
        )
        .values(last_modified=later_last_modified())
    )


def upsert_external_groups(
    db_session: Session,
    cc_pair_id: int,
    external_groups: list[ExternalUserGroup],
    source: DocumentSource,
    owning_attempt_id: int | None = None,
) -> None:
    """
    Batch upsert external user groups using INSERT ... ON CONFLICT DO UPDATE.
    With owning_attempt_id, the write happens only while that group sync
    attempt is IN_PROGRESS (see lock_external_group_sync_attempt_if_owned).
    - For existing rows (same user_id, external_user_group_id, cc_pair_id),
      sets stale=False
    - For new rows, inserts with stale=False
    - Same logic for PublicExternalUserGroup
    """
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
    if owning_attempt_id is not None:
        lock_external_group_sync_attempt_if_owned(owning_attempt_id, db_session)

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
                    "stale": False,
                }
            )

        if external_group.gives_anyone_access:
            public_group_mappings.append(
                {
                    "external_user_group_id": external_group_id,
                    "cc_pair_id": cc_pair_id,
                    "stale": False,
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
            set_={"stale": False},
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
            set_={"stale": False},
        )
        db_session.execute(stmt)

    db_session.commit()


def remove_stale_external_groups(
    db_session: Session,
    cc_pair_id: int,
    owning_attempt_id: int | None = None,
) -> None:
    """Deletes the rows no sync cycle re-confirmed. With owning_attempt_id, the
    delete happens only while that group sync attempt is IN_PROGRESS."""
    if owning_attempt_id is not None:
        lock_external_group_sync_attempt_if_owned(owning_attempt_id, db_session)
    db_session.execute(
        delete(User__ExternalUserGroupId).where(
            User__ExternalUserGroupId.cc_pair_id == cc_pair_id,
            User__ExternalUserGroupId.stale.is_(True),
        )
    )
    no_longer_public_group_ids = db_session.scalars(
        delete(PublicExternalUserGroup)
        .where(
            PublicExternalUserGroup.cc_pair_id == cc_pair_id,
            PublicExternalUserGroup.stale.is_(True),
        )
        .returning(PublicExternalUserGroup.external_user_group_id)
    ).all()
    _mark_group_documents_for_sync__no_commit(
        db_session, cc_pair_id, no_longer_public_group_ids
    )
    db_session.commit()


def _is_membership_of(user_id: UUID) -> ColumnElement[bool]:
    """The user's own memberships and those of the placeholder users whose
    email the user links."""
    linked_placeholder_ids = (
        select(User.id)  # ty: ignore[no-matching-overload]
        .join(UserLinkedEmail, UserLinkedEmail.email == User.email)
        .where(
            UserLinkedEmail.user_id == user_id,
            User.account_type == AccountType.EXT_PERM_USER,
        )
    )
    return or_(
        User__ExternalUserGroupId.user_id == user_id,
        User__ExternalUserGroupId.user_id.in_(linked_placeholder_ids),
    )


def fetch_external_groups_for_user(
    db_session: Session,
    user_id: UUID,
) -> Sequence[User__ExternalUserGroupId]:
    return db_session.scalars(
        select(User__ExternalUserGroupId).where(_is_membership_of(user_id))
    ).all()


def fetch_external_groups_for_user_email_and_group_ids(
    db_session: Session,
    user_email: str,
    group_ids: list[str],
) -> list[User__ExternalUserGroupId]:
    user = get_user_by_email(db_session=db_session, email=user_email)
    if user is None:
        return []
    user_ext_groups = db_session.scalars(
        select(User__ExternalUserGroupId).where(
            _is_membership_of(user.id),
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
        select(func.unnest(Document.external_user_group_ids).label("group_id"))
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
        select(func.unnest(HierarchyNode.external_user_group_ids).label("group_id"))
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
    referenced = union(document_group_ids, node_group_ids).subquery()
    return set(
        db_session.scalars(
            select(referenced.c.group_id).where(
                referenced.c.group_id.startswith(group_id_prefix, autoescape=True)
            )
        ).all()
    )
