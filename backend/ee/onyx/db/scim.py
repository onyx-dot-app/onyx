"""SCIM Data Access Layer.

All database operations for SCIM provisioning — token management, user
mappings, and group mappings. Extends the base DAL (see ``onyx.db.dal``).

Usage from FastAPI::

    def get_scim_dal(db_session: Session = Depends(get_session)) -> ScimDAL:
        return ScimDAL(db_session)

    @router.post("/tokens")
    def create_token(dal: ScimDAL = Depends(get_scim_dal)) -> ...:
        token = dal.create_token(name=..., hashed_token=..., ...)
        dal.commit()
        return token

Usage from background tasks::

    with ScimDAL.from_tenant("tenant_abc") as dal:
        mapping = dal.create_user_mapping(external_id="idp-123", user_id=uid)
        dal.commit()
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection
from uuid import UUID

from sqlalchemy import Select, SQLColumnExpression, func, or_, select, text
from sqlalchemy import delete as sa_delete
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from ee.onyx.server.scim.filtering import ScimFilter, ScimFilterOperator
from ee.onyx.server.scim.models import ScimMappingFields
from ee.onyx.server.scim.providers.base import deserialize_emails
from onyx.db.dal import DAL
from onyx.db.enums import AccountType, GrantSource, Permission
from onyx.db.integration_connection import delete_connections_for_user__no_commit
from onyx.db.models import (
    PermissionGrant,
    ScimGroupMapping,
    ScimToken,
    ScimUserMapping,
    User,
    User__UserGroup,
    UserGroup,
)
from onyx.db.permissions import SKIP_USER_PERMISSIONS
from onyx.db.users import (
    reconcile_user_email__no_commit,
    release_personas_owned_by_user__no_commit,
)
from onyx.utils.logger import setup_logger

logger = setup_logger()


class ScimDAL(DAL):
    """Data Access Layer for SCIM provisioning operations.

    Methods mutate but do NOT commit — call ``dal.commit()`` explicitly
    when you want to persist changes. This follows the existing ``_no_commit``
    convention and lets callers batch multiple operations into one transaction.
    """

    def create_token(
        self,
        name: str,
        hashed_token: str,
        token_display: str,
        created_by_id: UUID,
    ) -> ScimToken:
        """Create a new SCIM bearer token.

        Only one token is active at a time — this method automatically revokes
        all existing active tokens before creating the new one.
        """
        active_tokens = list(
            self._session.scalars(
                select(ScimToken).where(ScimToken.is_active.is_(True))
            ).all()
        )
        for t in active_tokens:
            t.is_active = False

        token = ScimToken(
            name=name,
            hashed_token=hashed_token,
            token_display=token_display,
            created_by_id=created_by_id,
        )
        self._session.add(token)
        self._session.flush()
        return token

    def get_active_token(self) -> ScimToken | None:
        """Return the single currently active token, or None."""
        return self._session.scalar(
            select(ScimToken).where(ScimToken.is_active.is_(True))
        )

    def get_token_by_hash(self, hashed_token: str) -> ScimToken | None:
        """Look up a token by its SHA-256 hash."""
        return self._session.scalar(
            select(ScimToken).where(ScimToken.hashed_token == hashed_token)
        )

    def revoke_token(self, token_id: int) -> None:
        """Deactivate a token by ID.

        Raises:
            ValueError: If the token does not exist.
        """
        token = self._session.get(ScimToken, token_id)
        if not token:
            raise ValueError(f"SCIM token with id {token_id} not found")
        token.is_active = False

    def update_token_last_used(self, token_id: int) -> None:
        """Update the last_used_at timestamp for a token."""
        token = self._session.get(ScimToken, token_id)
        if token:
            token.last_used_at = func.now()

    def create_user_mapping(
        self,
        external_id: str | None,
        user_id: UUID,
        scim_username: str | None = None,
        fields: ScimMappingFields | None = None,
    ) -> ScimUserMapping:
        """Create a SCIM mapping for a user.

        ``external_id`` may be ``None`` when the IdP omits it (RFC 7643
        allows this). The mapping still marks the user as SCIM-managed.
        """
        f = fields or ScimMappingFields()
        mapping = ScimUserMapping(
            external_id=external_id,
            user_id=user_id,
            scim_username=scim_username,
            department=f.department,
            manager=f.manager,
            given_name=f.given_name,
            family_name=f.family_name,
            scim_emails_json=f.scim_emails_json,
        )
        self._session.add(mapping)
        self._session.flush()
        return mapping

    def get_user_mapping_by_external_id(
        self, external_id: str
    ) -> ScimUserMapping | None:
        """Look up a user mapping by the IdP's external identifier."""
        return self._session.scalar(
            select(ScimUserMapping).where(ScimUserMapping.external_id == external_id)
        )

    def get_user_mapping_by_user_id(self, user_id: UUID) -> ScimUserMapping | None:
        """Look up a user mapping by the Onyx user ID."""
        return self._session.scalar(
            select(ScimUserMapping).where(ScimUserMapping.user_id == user_id)
        )

    def get_user_mapping_by_scim_username(
        self, scim_username: str
    ) -> ScimUserMapping | None:
        """Look up a user mapping by the provisioned userName (case-insensitive)."""
        return self._session.scalar(
            select(ScimUserMapping).where(
                func.lower(ScimUserMapping.scim_username) == scim_username.lower()
            )
        )

    def list_user_mappings(
        self,
        start_index: int = 1,
        count: int = 100,
    ) -> tuple[list[ScimUserMapping], int]:
        """List user mappings with SCIM-style pagination.

        Args:
            start_index: 1-based start index (SCIM convention).
            count: Maximum number of results to return.

        Returns:
            A tuple of (mappings, total_count).
        """
        total = (
            self._session.scalar(select(func.count()).select_from(ScimUserMapping)) or 0
        )

        offset = max(start_index - 1, 0)
        mappings = list(
            self._session.scalars(
                select(ScimUserMapping)
                .order_by(ScimUserMapping.id)
                .offset(offset)
                .limit(count)
            ).all()
        )

        return mappings, total

    def update_user_mapping_external_id(
        self,
        mapping_id: int,
        external_id: str,
    ) -> ScimUserMapping:
        """Update the external ID on a user mapping.

        Raises:
            ValueError: If the mapping does not exist.
        """
        mapping = self._session.get(ScimUserMapping, mapping_id)
        if not mapping:
            raise ValueError(f"SCIM user mapping with id {mapping_id} not found")
        mapping.external_id = external_id
        return mapping

    def reassign_user_mapping(
        self, mapping: ScimUserMapping, new_user_id: UUID
    ) -> None:
        """Point a SCIM mapping at a different user (rename-collision adoption)."""
        mapping.user_id = new_user_id

    def delete_user_mapping(self, mapping_id: int) -> None:
        """Delete a user mapping by ID. No-op if already deleted."""
        mapping = self._session.get(ScimUserMapping, mapping_id)
        if not mapping:
            logger.warning("SCIM user mapping %d not found during delete", mapping_id)
            return
        self._session.delete(mapping)

    def get_user(self, user_id: UUID) -> User | None:
        """Fetch a user by ID."""
        return self._session.scalar(
            select(User).where(User.id == user_id)  # ty: ignore[invalid-argument-type]
        )

    def get_user_by_email(self, email: str) -> User | None:
        """Fetch a user by email (case-insensitive)."""
        return self._session.scalar(
            select(User).where(func.lower(User.email) == func.lower(email))
        )

    def _active_provisioned_emails(self) -> Select[tuple[str]]:
        # User.email is mistyped by ty, breaking the select() overload match.
        return (
            select(User.email)  # ty: ignore[no-matching-overload]
            .join(ScimUserMapping, ScimUserMapping.user_id == User.id)
            .where(
                User.is_active.is_(True),  # ty: ignore[unresolved-attribute]
                User.account_type.notin_([AccountType.BOT, AccountType.EXT_PERM_USER]),
            )
        )

    def list_active_provisioned_emails(self) -> list[str]:
        """The addresses of the active users that SCIM manages."""
        return list(self._session.scalars(self._active_provisioned_emails()))

    def lock_active_provisioned_emails(self, emails: Collection[str]) -> list[str]:
        """The addresses among ``emails`` that still belong to an active
        SCIM-managed user, with those user rows locked until the caller's
        transaction ends. That holds back a rename, deactivation or delete of
        them. The wait for the locks is bounded."""
        if not emails:
            return []
        self._session.execute(text("SET LOCAL lock_timeout = '10s'"))
        locked = list(
            self._session.scalars(
                self._active_provisioned_emails()
                .where(func.lower(User.email).in_([e.lower() for e in emails]))
                .order_by(User.id)  # ty: ignore[invalid-argument-type]
                .with_for_update(of=User)
            )
        )
        self._session.execute(text("SET LOCAL lock_timeout = DEFAULT"))
        return locked

    def list_provisioned_users_with_prior_emails(self) -> list[User]:
        """The SCIM-managed users that were renamed at least once."""
        return list(
            self._session.scalars(
                select(User)
                .options(*SKIP_USER_PERMISSIONS)
                .join(ScimUserMapping, ScimUserMapping.user_id == User.id)
                .where(func.cardinality(User.prior_emails) > 0)
            ).unique()
        )

    def add_user(self, user: User) -> None:
        """Add a new user to the session and flush to assign an ID."""
        self._session.add(user)
        self._session.flush()

    def update_user(
        self,
        user: User,
        *,
        email: str | None = None,
        is_active: bool | None = None,
        personal_name: str | None = None,
        promote_to_standard: bool = False,
    ) -> str | None:
        """Update user attributes. Only sets fields that are provided.

        A rename runs the same reconciliation a login-driven one does, so the
        replaced address keeps reaching documents whose indexed ACLs still name
        it and every other row keyed by the address moves with it.

        Promotion turns a shadow EXT_PERM_USER into a STANDARD account and sets
        ``is_verified``: the IdP vouches for the address, and SSO login never
        touches the flag on a row that is already web-login, so the row would
        otherwise sit behind REQUIRE_EMAIL_VERIFICATION.

        Returns the address that a rename replaced, read under the user row
        lock that the reconciliation takes, or None when the address stays.
        """
        replaced_email: str | None = None
        if email is not None:
            reconciled = reconcile_user_email__no_commit(user.id, email, self._session)
            if reconciled is not None:
                replaced_email = reconciled[0]
        if is_active is False:
            self.deactivate_user(user)
        elif is_active:
            user.is_active = True
        if personal_name is not None:
            user.personal_name = personal_name
        if promote_to_standard:
            user.account_type = AccountType.STANDARD
            user.is_verified = True
        return replaced_email

    def lock_user(self, user: User) -> None:
        """Take the user's row lock and reload the row, so its address is the
        one a concurrent rename committed."""
        # A User load joins its OAuth accounts, which FOR UPDATE refuses, so
        # the lock reads the key alone.
        self._session.execute(
            select(User.id)  # ty: ignore[no-matching-overload]
            .where(User.id == user.id)
            .with_for_update()
        )
        self._session.refresh(user)

    def deactivate_user(self, user: User) -> None:
        """Mark a user as inactive, hand their agents to the admins and delete
        their integration connections."""
        user.is_active = False
        release_personas_owned_by_user__no_commit(self._session, user.id)
        delete_connections_for_user__no_commit(self._session, user.id)

    def list_users(
        self,
        scim_filter: ScimFilter | None,
        start_index: int = 1,
        count: int = 100,
    ) -> tuple[list[tuple[User, ScimUserMapping | None]], int]:
        """Query users with optional SCIM filter and pagination.

        Returns:
            A tuple of (list of (user, mapping) pairs, total_count).

        Raises:
            ValueError: If the filter uses an unsupported attribute.
        """
        # Inner-join with ScimUserMapping so only SCIM-managed users appear.
        # Pre-existing system accounts (anonymous, admin, etc.) are excluded
        # unless they were explicitly linked via SCIM provisioning.
        query = (
            select(User)
            .join(ScimUserMapping, ScimUserMapping.user_id == User.id)
            .where(
                User.account_type.notin_([AccountType.BOT, AccountType.EXT_PERM_USER])
            )
        )

        if scim_filter:
            attr = scim_filter.attribute.lower()
            if attr == "username":
                # userName matches the provisioned userName, so IdP matching
                # survives the email diverging from it (identity decoupling).
                # Legacy mappings without one fall back to the email.
                query = _apply_scim_string_op(
                    query,
                    func.coalesce(ScimUserMapping.scim_username, User.email),
                    scim_filter,
                )
            elif attr == "active":
                query = query.where(
                    User.is_active.is_(  # ty: ignore[unresolved-attribute]
                        scim_filter.value.lower() == "true"
                    )
                )
            elif attr == "externalid":
                mapping = self.get_user_mapping_by_external_id(scim_filter.value)
                if not mapping:
                    return [], 0
                query = query.where(
                    User.id == mapping.user_id  # ty: ignore[invalid-argument-type]
                )
            else:
                raise ValueError(
                    f"Unsupported filter attribute: {scim_filter.attribute}"
                )

        # Count total matching rows first, then paginate. SCIM uses 1-based
        # indexing (RFC 7644 §3.4.2), so we convert to a 0-based offset.
        total = (
            self._session.scalar(select(func.count()).select_from(query.subquery()))
            or 0
        )

        offset = max(start_index - 1, 0)
        users = list(
            self._session.scalars(
                query.order_by(User.id)  # ty: ignore[invalid-argument-type]
                .offset(offset)
                .limit(count)
            )
            .unique()
            .all()
        )

        # Batch-fetch SCIM mappings to avoid N+1 queries
        mapping_map = self._get_user_mappings_batch([u.id for u in users])
        return [(u, mapping_map.get(u.id)) for u in users], total

    def sync_user_external_id(
        self,
        user_id: UUID,
        new_external_id: str | None,
        scim_username: str | None = None,
        fields: ScimMappingFields | None = None,
    ) -> None:
        """Sync the SCIM mapping for a user.

        If a mapping already exists, its fields are updated (including
        setting ``external_id`` to ``None`` when the IdP omits it).
        If no mapping exists and ``new_external_id`` is provided, a new
        mapping is created.  A mapping is never deleted here — SCIM-managed
        users must retain their mapping to remain visible in ``GET /Users``.

        When *fields* is provided, all mapping fields are written
        unconditionally — including ``None`` values — so that a caller can
        clear a previously-set field (e.g. removing a department).
        """
        mapping = self.get_user_mapping_by_user_id(user_id)
        if mapping:
            if mapping.external_id != new_external_id:
                mapping.external_id = new_external_id
            if scim_username is not None:
                mapping.scim_username = scim_username
            if fields is not None:
                mapping.department = fields.department
                mapping.manager = fields.manager
                mapping.given_name = fields.given_name
                mapping.family_name = fields.family_name
                mapping.scim_emails_json = fields.scim_emails_json
        elif new_external_id:
            self.create_user_mapping(
                external_id=new_external_id,
                user_id=user_id,
                scim_username=scim_username,
                fields=fields,
            )

    def _get_user_mappings_batch(
        self, user_ids: list[UUID]
    ) -> dict[UUID, ScimUserMapping]:
        """Batch-fetch SCIM user mappings keyed by user ID."""
        if not user_ids:
            return {}
        mappings = self._session.scalars(
            select(ScimUserMapping).where(ScimUserMapping.user_id.in_(user_ids))
        ).all()
        return {m.user_id: m for m in mappings}

    def get_user_groups(self, user_id: UUID) -> list[tuple[int, str]]:
        """Get groups a user belongs to as ``(group_id, group_name)`` pairs.

        Excludes groups marked for deletion.
        """
        rels = self._session.scalars(
            select(User__UserGroup).where(User__UserGroup.user_id == user_id)
        ).all()

        group_ids = [r.user_group_id for r in rels]
        if not group_ids:
            return []

        groups = self._session.scalars(
            select(UserGroup).where(
                UserGroup.id.in_(group_ids),
                UserGroup.is_up_for_deletion.is_(False),
            )
        ).all()
        return [(g.id, g.name) for g in groups]

    def get_users_groups_batch(
        self, user_ids: list[UUID]
    ) -> dict[UUID, list[tuple[int, str]]]:
        """Batch-fetch group memberships for multiple users.

        Returns a mapping of ``user_id → [(group_id, group_name), ...]``.
        Avoids N+1 queries when building user list responses.
        """
        if not user_ids:
            return {}

        rels = self._session.scalars(
            select(User__UserGroup).where(User__UserGroup.user_id.in_(user_ids))
        ).all()

        group_ids = list({r.user_group_id for r in rels})
        if not group_ids:
            return {}

        groups = self._session.scalars(
            select(UserGroup).where(
                UserGroup.id.in_(group_ids),
                UserGroup.is_up_for_deletion.is_(False),
            )
        ).all()
        groups_by_id = {g.id: g.name for g in groups}

        result: dict[UUID, list[tuple[int, str]]] = {}
        for r in rels:
            if r.user_id and r.user_group_id in groups_by_id:
                result.setdefault(r.user_id, []).append(
                    (r.user_group_id, groups_by_id[r.user_group_id])
                )
        return result

    def create_group_mapping(
        self,
        external_id: str,
        user_group_id: int,
    ) -> ScimGroupMapping:
        """Create a mapping between a SCIM externalId and an Onyx user group."""
        mapping = ScimGroupMapping(external_id=external_id, user_group_id=user_group_id)
        self._session.add(mapping)
        self._session.flush()
        return mapping

    def get_group_mapping_by_external_id(
        self, external_id: str
    ) -> ScimGroupMapping | None:
        """Look up a group mapping by the IdP's external identifier."""
        return self._session.scalar(
            select(ScimGroupMapping).where(ScimGroupMapping.external_id == external_id)
        )

    def get_group_mapping_by_group_id(
        self, user_group_id: int
    ) -> ScimGroupMapping | None:
        """Look up a group mapping by the Onyx user group ID."""
        return self._session.scalar(
            select(ScimGroupMapping).where(
                ScimGroupMapping.user_group_id == user_group_id
            )
        )

    def list_group_mappings(
        self,
        start_index: int = 1,
        count: int = 100,
    ) -> tuple[list[ScimGroupMapping], int]:
        """List group mappings with SCIM-style pagination.

        Args:
            start_index: 1-based start index (SCIM convention).
            count: Maximum number of results to return.

        Returns:
            A tuple of (mappings, total_count).
        """
        total = (
            self._session.scalar(select(func.count()).select_from(ScimGroupMapping))
            or 0
        )

        offset = max(start_index - 1, 0)
        mappings = list(
            self._session.scalars(
                select(ScimGroupMapping)
                .order_by(ScimGroupMapping.id)
                .offset(offset)
                .limit(count)
            ).all()
        )

        return mappings, total

    def delete_group_mapping(self, mapping_id: int) -> None:
        """Delete a group mapping by ID. No-op if already deleted."""
        mapping = self._session.get(ScimGroupMapping, mapping_id)
        if not mapping:
            logger.warning("SCIM group mapping %d not found during delete", mapping_id)
            return
        self._session.delete(mapping)

    def get_group(self, group_id: int) -> UserGroup | None:
        """Fetch a group by ID, returning None if deleted or missing."""
        group = self._session.get(UserGroup, group_id)
        if group and group.is_up_for_deletion:
            return None
        return group

    def get_group_by_name(self, name: str) -> UserGroup | None:
        """Fetch a group by exact name."""
        return self._session.scalar(select(UserGroup).where(UserGroup.name == name))

    def add_group(self, group: UserGroup) -> None:
        """Add a new group to the session and flush to assign an ID."""
        self._session.add(group)
        self._session.flush()

    def add_permission_grant_to_group(
        self,
        group_id: int,
        permission: Permission,
        grant_source: GrantSource,
    ) -> None:
        """Grant a permission to a group and flush."""
        self._session.add(
            PermissionGrant(
                group_id=group_id,
                permission=permission,
                grant_source=grant_source,
            )
        )
        self._session.flush()

    def update_group(
        self,
        group: UserGroup,
        *,
        name: str | None = None,
    ) -> None:
        """Update group attributes and set the modification timestamp."""
        if name is not None:
            group.name = name
        group.time_last_modified_by_user = func.now()

    def delete_group(self, group: UserGroup) -> None:
        """Delete a group from the session."""
        self._session.delete(group)

    def list_groups(
        self,
        scim_filter: ScimFilter | None,
        start_index: int = 1,
        count: int = 100,
    ) -> tuple[list[tuple[UserGroup, str | None]], int]:
        """Query groups with optional SCIM filter and pagination.

        Returns:
            A tuple of (list of (group, external_id) pairs, total_count).

        Raises:
            ValueError: If the filter uses an unsupported attribute.
        """
        query = select(UserGroup).where(UserGroup.is_up_for_deletion.is_(False))

        if scim_filter:
            attr = scim_filter.attribute.lower()
            if attr == "displayname":
                query = _apply_scim_string_op(query, UserGroup.name, scim_filter)
            elif attr == "externalid":
                mapping = self.get_group_mapping_by_external_id(scim_filter.value)
                if not mapping:
                    return [], 0
                query = query.where(UserGroup.id == mapping.user_group_id)
            else:
                raise ValueError(
                    f"Unsupported filter attribute: {scim_filter.attribute}"
                )

        total = (
            self._session.scalar(select(func.count()).select_from(query.subquery()))
            or 0
        )

        offset = max(start_index - 1, 0)
        groups = list(
            self._session.scalars(
                query.order_by(UserGroup.id).offset(offset).limit(count)
            ).all()
        )

        ext_id_map = self._get_group_external_ids([g.id for g in groups])
        return [(g, ext_id_map.get(g.id)) for g in groups], total

    def get_group_members(self, group_id: int) -> list[tuple[UUID, str | None]]:
        """Get group members as (user_id, email) pairs."""
        return self.get_groups_members_batch([group_id])[group_id]

    def get_groups_members_batch(
        self, group_ids: list[int]
    ) -> dict[int, list[tuple[UUID, str | None]]]:
        """Get the (user_id, email) pairs of each group, empty for a group with
        no members."""
        members: dict[int, list[tuple[UUID, str | None]]] = {
            group_id: [] for group_id in group_ids
        }
        if not group_ids:
            return members

        in_groups = User__UserGroup.user_group_id.in_(group_ids)
        # The whole row, not two columns: an index-only scan would change the
        # member order that identity providers get.
        rels = self._session.execute(
            select(User__UserGroup.__table__).where(in_groups)
        ).all()
        if not rels:
            return members

        emails = dict(
            self._session.execute(
                select(User.id, User.email).where(  # ty: ignore[no-matching-overload]
                    User.id.in_(  # ty: ignore[unresolved-attribute]
                        select(User__UserGroup.user_id).where(in_groups)
                    )
                )
            )
            .tuples()
            .all()
        )
        for rel in rels:
            members[rel.user_group_id].append((rel.user_id, emails.get(rel.user_id)))
        return members

    def validate_member_ids(self, uuids: list[UUID]) -> list[UUID]:
        """Return the subset of UUIDs that don't exist as users.

        Returns an empty list if all IDs are valid.
        """
        if not uuids:
            return []
        existing_ids = set(
            self._session.scalars(
                select(User.id).where(  # ty: ignore[no-matching-overload]
                    User.id.in_(uuids)  # ty: ignore[unresolved-attribute]
                )
            )
        )
        return [uid for uid in uuids if uid not in existing_ids]

    def upsert_group_members(self, group_id: int, user_ids: list[UUID]) -> None:
        """Add user-group relationships, ignoring duplicates."""
        if not user_ids:
            return
        self._session.execute(
            pg_insert(User__UserGroup)
            .values([{"user_id": uid, "user_group_id": group_id} for uid in user_ids])
            .on_conflict_do_nothing(
                index_elements=[
                    User__UserGroup.user_group_id,
                    User__UserGroup.user_id,
                ]
            )
        )

    def replace_group_members(self, group_id: int, user_ids: list[UUID]) -> list[UUID]:
        """Replace all members of a group, leaving retained members' rows untouched.

        Diffs rather than delete-all-then-reinsert: the membership row carries
        ``is_manager``, and ``upsert_group_members`` doesn't name that column, so
        re-inserting a retained member silently demotes them to the server_default.
        IdPs push a full ``PUT /Groups`` on routine reconciliation, so delete-all
        would strip every group manager on each sync, unaudited.
        """
        requested = set(user_ids)
        current = {
            uid
            for uid in self._session.scalars(
                select(User__UserGroup.user_id).where(
                    User__UserGroup.user_group_id == group_id
                )
            )
            if uid is not None
        }
        removed = self.remove_group_members(group_id, list(current - requested))
        self.upsert_group_members(group_id, list(requested - current))
        return removed

    def remove_group_members(self, group_id: int, user_ids: list[UUID]) -> list[UUID]:
        """Remove specific members from a group. Returns the ids it removed."""
        if not user_ids:
            return []
        return [
            user_id
            for user_id in self._session.scalars(
                sa_delete(User__UserGroup)
                .where(
                    User__UserGroup.user_group_id == group_id,
                    User__UserGroup.user_id.in_(user_ids),
                )
                .returning(User__UserGroup.user_id)
            )
            if user_id is not None
        ]

    def delete_group_with_members(self, group: UserGroup) -> list[UUID]:
        """Remove all member relationships and delete the group. Returns the ids
        of the members it removed."""
        removed = [
            user_id
            for user_id in self._session.scalars(
                sa_delete(User__UserGroup)
                .where(User__UserGroup.user_group_id == group.id)
                .returning(User__UserGroup.user_id)
            )
            if user_id is not None
        ]
        self._session.delete(group)
        return removed

    def sync_group_external_id(
        self, group_id: int, new_external_id: str | None
    ) -> None:
        """Create, update, or delete the external ID mapping for a group."""
        mapping = self.get_group_mapping_by_group_id(group_id)
        if new_external_id:
            if mapping:
                if mapping.external_id != new_external_id:
                    mapping.external_id = new_external_id
            else:
                self.create_group_mapping(
                    external_id=new_external_id, user_group_id=group_id
                )
        elif mapping:
            self.delete_group_mapping(mapping.id)

    def _get_group_external_ids(self, group_ids: list[int]) -> dict[int, str]:
        """Batch-fetch external IDs for a list of group IDs."""
        if not group_ids:
            return {}
        mappings = self._session.scalars(
            select(ScimGroupMapping).where(
                ScimGroupMapping.user_group_id.in_(group_ids)
            )
        ).all()
        return {m.user_group_id: m.external_id for m in mappings}


def _apply_scim_string_op(
    query: Select[tuple[User]] | Select[tuple[UserGroup]],
    column: SQLColumnExpression[str],
    scim_filter: ScimFilter,
) -> Select[tuple[User]] | Select[tuple[UserGroup]]:
    """Apply a SCIM string filter operator using SQLAlchemy column operators.

    Handles eq (case-insensitive exact), co (contains), and sw (starts with).
    SQLAlchemy's operators handle LIKE-pattern escaping internally.
    """
    val = scim_filter.value
    if scim_filter.operator == ScimFilterOperator.EQUAL:
        return query.where(func.lower(column) == val.lower())
    elif scim_filter.operator == ScimFilterOperator.CONTAINS:
        return query.where(column.icontains(val, autoescape=True))
    elif scim_filter.operator == ScimFilterOperator.STARTS_WITH:
        return query.where(column.istartswith(val, autoescape=True))
    else:
        raise ValueError(f"Unsupported string filter operator: {scim_filter.operator}")


def fetch_scim_email_aliases(db_session: Session) -> dict[str, str]:
    """Map each other lowercased address in a SCIM user's `emails` to the
    user's sign-in email. Skips an address another account signs in with or
    that more than one user lists, as its owner is not certain."""
    rows = db_session.execute(
        select(User.email, ScimUserMapping.scim_emails_json)  # ty: ignore[no-matching-overload]
        .select_from(ScimUserMapping)
        .join(User, User.id == ScimUserMapping.user_id)
        # Most rows list only the sign-in email, so skip them in SQL. Keep a row
        # whose one address is not the sign-in email, such as a renamed user's.
        .where(
            or_(
                ScimUserMapping.scim_emails_json.like('%"value"%"value"%'),
                func.strpos(
                    func.lower(ScimUserMapping.scim_emails_json),
                    '"' + func.lower(User.email) + '"',
                )
                == 0,
            )
        )
    ).all()
    owners_by_address: dict[str, set[str]] = defaultdict(set)
    for login_email, emails_json in rows:
        for email in deserialize_emails(emails_json, login_email):
            address = email.value.strip().lower()
            if address and address != login_email.lower():
                owners_by_address[address].add(login_email)
    if not owners_by_address:
        return {}

    login_addresses = set(
        db_session.scalars(
            select(func.lower(User.email)).where(
                func.lower(User.email).in_(list(owners_by_address)),
                User.account_type != AccountType.EXT_PERM_USER,
            )
        )
    )
    ambiguous = {
        address
        for address, owners in owners_by_address.items()
        if address in login_addresses or len(owners) > 1
    }
    if ambiguous:
        logger.warning(
            "Not matching %s to SCIM users: each is an account's sign-in email or listed for several users",
            sorted(ambiguous),
        )
    return {
        address: next(iter(owners))
        for address, owners in owners_by_address.items()
        if address not in ambiguous
    }
