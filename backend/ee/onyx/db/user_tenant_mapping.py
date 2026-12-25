"""Membership routing for the shared `public.user_tenant_mapping` catalog.

"Subject" throughout this module means the OAuth subject: the provider-issued
identifier for an account, which survives the user renaming their email address
at that provider. It is the `(oauth_name, account_id)` pair.
"""

from collections.abc import Sequence

from fastapi_users import exceptions
from sqlalchemy import delete, func, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from ee.onyx.db.license import acquire_seat_lock
from onyx.auth.invited_users import (
    get_invited_users,
    get_pending_users,
    write_invited_users,
    write_pending_users,
)
from onyx.db.engine.sql_engine import (
    get_catalog_session,
    get_session_with_tenant,
)
from onyx.db.models import User, UserTenantMapping, UserTenantMappingOAuthAccount
from onyx.db.utils import is_unique_violation
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.manage.models import TenantSnapshot
from onyx.utils.logger import setup_logger
from shared_configs.configs import MULTI_TENANT, POSTGRES_DEFAULT_SCHEMA
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR

logger = setup_logger()


def _oauth_identity_matches_mapping(
    oauth_name: str, account_id: str
) -> ColumnElement[bool]:
    return (
        select(UserTenantMappingOAuthAccount.oauth_name)
        .where(
            UserTenantMappingOAuthAccount.oauth_name == oauth_name,
            UserTenantMappingOAuthAccount.account_id == account_id,
            UserTenantMappingOAuthAccount.email == UserTenantMapping.email,
            UserTenantMappingOAuthAccount.tenant_id == UserTenantMapping.tenant_id,
        )
        .exists()
    )


def get_tenant_id_for_email(email: str) -> str:
    """Workspace of the address: its active membership, or else its only
    pending invitation.

    Writes nothing. Callers resolve a workspace before they know who is
    asking, so the invitation is accepted by ``accept_sole_invitation``, once
    the sign-in has succeeded.
    """
    if not MULTI_TENANT:
        return POSTGRES_DEFAULT_SCHEMA

    email = email.lower()
    with get_catalog_session() as db_session:
        result = db_session.execute(
            select(UserTenantMapping.tenant_id).where(
                UserTenantMapping.email == email,
                UserTenantMapping.active == True,  # noqa: E712
            )
        )
        tenant_id = result.scalar_one_or_none()

        # Only a single pending invitation resolves. Choosing among several
        # would enroll the user in a workspace they never accepted.
        if tenant_id is None:
            inactive_tenant_ids = (
                db_session.execute(
                    select(UserTenantMapping.tenant_id).where(
                        UserTenantMapping.email == email,
                        UserTenantMapping.active == False,  # noqa: E712
                    )
                )
                .scalars()
                .all()
            )
            if len(inactive_tenant_ids) == 1:
                tenant_id = inactive_tenant_ids[0]
            elif inactive_tenant_ids:
                logger.warning(
                    "Multiple pending invitations for one address require selection"
                )
                raise OnyxError(
                    OnyxErrorCode.CONFLICT,
                    "Multiple pending workspace invitations require an explicit "
                    "selection.",
                )

    if tenant_id is None:
        raise exceptions.UserNotExists()
    return tenant_id


def lookup_tenant_id_for_login(email: str) -> str | None:
    """Workspace this address may sign in to, resolved without side effects.

    SSO discovery runs before the user has authenticated. An address that
    names no single workspace resolves to None, where
    ``get_tenant_id_for_email`` raises, and the caller surfaces that as "no
    SSO here" rather than an error.
    """
    if not MULTI_TENANT:
        return POSTGRES_DEFAULT_SCHEMA

    email = email.lower()
    with get_catalog_session() as db_session:
        active_tenant_ids = (
            db_session.scalars(
                select(UserTenantMapping.tenant_id).where(
                    UserTenantMapping.email == email,
                    UserTenantMapping.active.is_(True),
                )
            )
            .unique()
            .all()
        )
        if len(active_tenant_ids) == 1:
            return active_tenant_ids[0]
        if active_tenant_ids:
            return None

        pending_tenant_ids = (
            db_session.scalars(
                select(UserTenantMapping.tenant_id).where(
                    UserTenantMapping.email == email,
                    UserTenantMapping.active.is_(False),
                )
            )
            .unique()
            .all()
        )
        return pending_tenant_ids[0] if len(pending_tenant_ids) == 1 else None


def resolve_tenant_id(
    email: str, oauth_name: str | None = None, account_id: str | None = None
) -> str | None:
    """Tenant this login belongs to, or None when it maps nowhere.

    An active subject membership wins because only the subject survives an
    address change. A superseded one ranks behind an active email membership,
    which is where an admin-initiated workspace move lands, and ahead of an
    address that maps nowhere or to several pending invitations.
    """
    superseded_tenant_id: str | None = None
    if oauth_name and account_id:
        tenant_id = get_tenant_id_for_oauth_account(oauth_name, account_id)
        if tenant_id:
            return tenant_id
        superseded_tenant_id = get_superseded_tenant_id_for_oauth_account(
            oauth_name, account_id
        )

    try:
        return get_tenant_id_for_email(email)
    except exceptions.UserNotExists:
        return superseded_tenant_id
    except OnyxError:
        # A linked subject names exactly one workspace, so it settles an address
        # the caller would otherwise have to disambiguate.
        if superseded_tenant_id is None:
            raise
        return superseded_tenant_id


def _oauth_account_tenant_id(
    oauth_name: str, account_id: str, *, active: bool
) -> str | None:
    # A subject links to at most one mapping row, so this cannot be ambiguous.
    with get_catalog_session() as db_session:
        return db_session.scalar(
            select(UserTenantMapping.tenant_id).where(
                _oauth_identity_matches_mapping(oauth_name, account_id),
                UserTenantMapping.active.is_(active),
            )
        )


def get_tenant_id_for_oauth_account(oauth_name: str, account_id: str) -> str | None:
    """Active workspace of an IdP subject, or None when it maps nowhere.

    Returns the default schema outside multi-tenant.
    """
    if not MULTI_TENANT:
        return POSTGRES_DEFAULT_SCHEMA

    return _oauth_account_tenant_id(oauth_name, account_id, active=True)


def get_superseded_tenant_id_for_oauth_account(
    oauth_name: str, account_id: str
) -> str | None:
    """Workspace of a membership that yielded the email address it was filed under.

    Leaving a workspace deletes the mapping, so an inactive linked row is still a
    real membership. It yields when its owner joins another workspace under the
    same address, or when a different person takes that address over.
    """
    if not MULTI_TENANT:
        return None

    return _oauth_account_tenant_id(oauth_name, account_id, active=False)


def user_owns_a_tenant(email: str) -> bool:
    email = email.lower()
    with get_catalog_session() as db_session:
        result = (
            db_session.query(UserTenantMapping)
            .filter(UserTenantMapping.email == email)
            .first()
        )
        return result is not None


def is_active_member(
    tenant_id: str,
    email: str,
    oauth_subject: tuple[str, str] | None = None,
) -> bool:
    """Check the authenticated address or subject without accepting an invitation."""
    if not MULTI_TENANT:
        return False
    identity = UserTenantMapping.email == email.lower()
    if oauth_subject is not None:
        identity = or_(identity, _oauth_identity_matches_mapping(*oauth_subject))
    query = select(UserTenantMapping.tenant_id).where(
        UserTenantMapping.tenant_id == tenant_id,
        UserTenantMapping.active.is_(True),
        identity,
    )
    with get_catalog_session() as session:
        return session.scalar(query) is not None


def ensure_tenant_membership(
    email: str, tenant_id: str, oauth_name: str, account_id: str
) -> None:
    """Record an active workspace membership for someone the IdP just vouched for.

    A first SSO login creates the user inside the workspace schema, but nothing
    else writes the catalog row that makes them a member. Without it they are
    unbilled, unresolvable by address, and cannot link an IdP subject.

    `add_users_to_tenant` guarantees a row exists (active, with the seat billed,
    when they belong nowhere else). If it leaves the row inactive because they are
    active in another workspace, or an invitation was already pending, the
    vouching login is the acceptance: activate it, retire the rival, and move this
    login's subject onto it.

    Blocks on the tenant's seat lock, and on Stripe when it bills a seat, so
    an async caller runs it in a thread.
    """
    if not MULTI_TENANT:
        return

    normalized_email = email.lower()
    # Every pinned login of a member gets here, and none of them needs the
    # seat lock.
    if is_active_member(tenant_id, normalized_email):
        return
    add_users_to_tenant([normalized_email], tenant_id)

    with get_catalog_session() as db_session:
        mapping = db_session.get(UserTenantMapping, (normalized_email, tenant_id))
        needs_activation = mapping is not None and not mapping.active

    if needs_activation:
        accept_user_invite(normalized_email, tenant_id, [(oauth_name, account_id)])


def record_oauth_identity(
    email: str, tenant_id: str, oauth_name: str, account_id: str
) -> None:
    """Link the IdP subject to this user's mapping row so resolution survives
    an address change at the provider.

    A subject links to one mapping, and the first linked row wins: a later
    login whose address maps elsewhere never re-links it, so address
    reassignment cannot steal a linked identity.

    No-op outside multi-tenant, where the mapping tables are not provisioned.
    """
    if not MULTI_TENANT:
        return

    normalized_email = email.lower()
    with get_catalog_session() as db_session:
        if db_session.get(UserTenantMapping, (normalized_email, tenant_id)) is None:
            logger.info("No mapping row to link in tenant %s", tenant_id)
            return

        inserted = db_session.execute(
            pg_insert(UserTenantMappingOAuthAccount)
            .values(
                oauth_name=oauth_name,
                account_id=account_id,
                email=normalized_email,
                tenant_id=tenant_id,
            )
            .on_conflict_do_nothing(
                index_elements=[
                    UserTenantMappingOAuthAccount.oauth_name,
                    UserTenantMappingOAuthAccount.account_id,
                ]
            )
            .returning(
                UserTenantMappingOAuthAccount.email,
                UserTenantMappingOAuthAccount.tenant_id,
            )
        ).one_or_none()
        if inserted is None:
            owner = db_session.execute(
                select(
                    UserTenantMappingOAuthAccount.email,
                    UserTenantMappingOAuthAccount.tenant_id,
                ).where(
                    UserTenantMappingOAuthAccount.oauth_name == oauth_name,
                    UserTenantMappingOAuthAccount.account_id == account_id,
                )
            ).one_or_none()
            if owner is None or tuple(owner) != (normalized_email, tenant_id):
                logger.warning(
                    "OAuth identity is already linked to another tenant mapping"
                )
                return
        db_session.commit()


def forget_oauth_identities(tenant_id: str, oauth_name: str) -> None:
    """Drop this workspace's catalog copies of one provider's links, so a deleted
    provider's subjects stop resolving to this workspace."""
    if not MULTI_TENANT:
        return

    with get_catalog_session() as db_session:
        db_session.execute(
            delete(UserTenantMappingOAuthAccount).where(
                UserTenantMappingOAuthAccount.tenant_id == tenant_id,
                UserTenantMappingOAuthAccount.oauth_name == oauth_name,
            )
        )
        db_session.commit()


def forget_user_oauth_identities(
    tenant_id: str, oauth_name: str, account_ids: Sequence[str]
) -> None:
    """Drop this workspace's catalog copies of one user's links to one
    provider, so a removed link stops resolving to this workspace. By
    subject, because the catalog email can differ from the user's."""
    if not MULTI_TENANT or not account_ids:
        return

    with get_catalog_session() as db_session:
        db_session.execute(
            delete(UserTenantMappingOAuthAccount).where(
                UserTenantMappingOAuthAccount.tenant_id == tenant_id,
                UserTenantMappingOAuthAccount.oauth_name == oauth_name,
                UserTenantMappingOAuthAccount.account_id.in_(account_ids),
            )
        )
        db_session.commit()


def _association_ownership_filter(
    identities: Sequence[tuple[str, str]],
) -> ColumnElement[bool]:
    association_mapping_keys = select(
        UserTenantMappingOAuthAccount.email,
        UserTenantMappingOAuthAccount.tenant_id,
    ).where(
        tuple_(
            UserTenantMappingOAuthAccount.oauth_name,
            UserTenantMappingOAuthAccount.account_id,
        ).in_(identities)
    )
    return tuple_(UserTenantMapping.email, UserTenantMapping.tenant_id).in_(
        association_mapping_keys
    )


def _is_address_active_elsewhere(
    db_session: Session, email: str, tenant_id: str
) -> bool:
    """Whether another workspace holds the active row for the address, which
    uq_user_active_email_idx allows only one of."""
    held_elsewhere = db_session.scalar(
        select(UserTenantMapping.tenant_id).where(
            UserTenantMapping.email == email,
            UserTenantMapping.tenant_id != tenant_id,
            UserTenantMapping.active == True,  # noqa: E712
        )
    )
    return held_elsewhere is not None


def rekey_user_mapping_email(
    new_email: str,
    tenant_id: str,
    oauth_identities: Sequence[tuple[str, str]],
    previous_email: str | None = None,
) -> None:
    """Collapse this tenant's membership rows for the user's linked subjects
    onto their new address, keeping one row and deleting the rest.

    An unmapped new address links no further subjects and resolves nowhere for
    a login that presents none, which is what provisions a second tenant.
    Ownership is matched by any linked subject, since the provider used for this
    login may not be the one that linked the row. ``previous_email`` names the
    row the caller is moving, since a tenant can hold several of this user's.

    No-op outside multi-tenant, where the mapping tables are not provisioned.
    """
    if not MULTI_TENANT:
        return

    identities = list(dict.fromkeys(oauth_identities))
    if not identities:
        logger.warning("No linked OAuth identity to rekey in tenant %s", tenant_id)
        return

    normalized_new_email = new_email.lower()
    with get_catalog_session() as db_session:
        # uq_user_active_email_idx spans tenants, so the address may already be
        # held. Moving the row onto it anyway would make the other tenant's row
        # answer this user's next login, and the subject link still resolves it.
        if _is_address_active_elsewhere(db_session, normalized_new_email, tenant_id):
            logger.warning(
                "Renamed address is active in another workspace, leaving the "
                "tenant %s mapping under its current address",
                tenant_id,
            )
            return

        matched_mappings = (
            db_session.query(UserTenantMapping)
            .filter(
                UserTenantMapping.tenant_id == tenant_id,
                _association_ownership_filter(identities),
            )
            .with_for_update()
            .all()
        )
        if not matched_mappings:
            logger.warning("No mapping row to rekey in tenant %s", tenant_id)
            return

        destination = (
            db_session.query(UserTenantMapping)
            .filter(
                UserTenantMapping.tenant_id == tenant_id,
                UserTenantMapping.email == normalized_new_email,
            )
            .with_for_update()
            .one_or_none()
        )
        candidate_keys = {(row.email, row.tenant_id) for row in matched_mappings}
        if destination is not None:
            candidate_keys.add((destination.email, destination.tenant_id))
        if db_session.scalar(
            select(UserTenantMappingOAuthAccount.account_id).where(
                tuple_(
                    UserTenantMappingOAuthAccount.email,
                    UserTenantMappingOAuthAccount.tenant_id,
                ).in_(list(candidate_keys)),
                ~tuple_(
                    UserTenantMappingOAuthAccount.oauth_name,
                    UserTenantMappingOAuthAccount.account_id,
                ).in_(identities),
            )
        ):
            logger.warning(
                "Mapping rows in tenant %s carry another identity's subject, "
                "leaving them as they are",
                tenant_id,
            )
            return

        if destination is None:
            normalized_previous = previous_email.lower() if previous_email else None
            destination = next(
                (
                    mapping
                    for mapping in matched_mappings
                    if mapping.email == normalized_previous
                ),
                None,
            ) or next(
                # No caller-named row, so fall back to keeping an active
                # membership active rather than reviving a retired one.
                (mapping for mapping in matched_mappings if mapping.active),
                matched_mappings[0],
            )
            destination.email = normalized_new_email

        source_mappings = [
            mapping for mapping in matched_mappings if mapping is not destination
        ]
        if source_mappings:
            association_accounts = (
                db_session.query(UserTenantMappingOAuthAccount)
                .filter(
                    tuple_(
                        UserTenantMappingOAuthAccount.email,
                        UserTenantMappingOAuthAccount.tenant_id,
                    ).in_(
                        [
                            (mapping.email, mapping.tenant_id)
                            for mapping in source_mappings
                        ]
                    ),
                    # A row can carry a stranger's subject, so scope the move to
                    # this user's. `identities` is every provider they have
                    # linked, not just the one used today, so none is stranded.
                    tuple_(
                        UserTenantMappingOAuthAccount.oauth_name,
                        UserTenantMappingOAuthAccount.account_id,
                    ).in_(identities),
                )
                .with_for_update()
                .all()
            )
            for account in association_accounts:
                account.email = destination.email
                account.tenant_id = destination.tenant_id

            # Land the FK moves before the source mappings are deleted, or
            # ON DELETE CASCADE takes the links with them.
            db_session.flush()

        destination.active = destination.active or any(
            mapping.active for mapping in source_mappings
        )
        for mapping in source_mappings:
            db_session.delete(mapping)

        db_session.commit()


def add_users_to_tenant(
    emails: list[str], tenant_id: str, is_new_tenant: bool = False
) -> list[str]:
    """
    Add users to a tenant. If a user has an active mapping elsewhere,
    they get an inactive (invitation) mapping until they accept.
    Returns the addresses that got a mapping.

    An invitation holds no seat, so most calls bill nothing. A new active
    mapping of an address that already has an active user in the tenant makes
    that user a member, and its seat is billed before the commit, so Stripe
    auto-billing fails the request closed on decline.

    ``is_new_tenant`` says that the tenant is being provisioned. Its first
    member is billed nothing: the tenant starts as a trial, and the control
    plane does not know it yet.
    """
    unique_emails = {email.lower() for email in emails}
    if not unique_emails:
        return []

    with get_catalog_session() as db_session:
        try:
            db_session.begin()

            # Before the row locks, as SCIM takes the two.
            acquire_seat_lock(db_session, tenant_id)

            # Batch query 1: Get all existing mappings for these emails to this tenant
            # Lock rows to prevent concurrent modifications
            existing_mappings = (
                db_session.query(UserTenantMapping)
                .filter(
                    UserTenantMapping.email.in_(unique_emails),
                    UserTenantMapping.tenant_id == tenant_id,
                )
                .with_for_update()
                .all()
            )
            emails_with_mapping = {m.email for m in existing_mappings}

            active_mappings = (
                db_session.query(UserTenantMapping)
                .filter(
                    UserTenantMapping.email.in_(unique_emails),
                    UserTenantMapping.active == True,  # noqa: E712
                )
                .all()
            )
            emails_with_active_mapping = {m.email for m in active_mappings}

            # Add mappings for emails that don't already have one to this tenant
            added_emails = sorted(unique_emails - emails_with_mapping)
            new_active_row = False
            for email in added_emails:
                # Create mapping: inactive if user belongs to another tenant (invitation),
                # active otherwise
                active = email not in emails_with_active_mapping
                new_active_row = new_active_row or active
                db_session.add(
                    UserTenantMapping(email=email, tenant_id=tenant_id, active=active)
                )

            if new_active_row and not is_new_tenant:
                from ee.onyx.server.scim.tenant_membership import (
                    bill_seats_added_by_rows,
                )

                bill_seats_added_by_rows(db_session, tenant_id)

            db_session.commit()
            logger.info("Successfully added users %s to tenant %s", emails, tenant_id)
            return added_emails

        except Exception:
            logger.exception("Failed to add users to tenant %s", tenant_id)
            db_session.rollback()
            raise


def join_tenant__no_commit(
    db_session: Session, email: str, tenant_id: str
) -> bool | None:
    """Give the address a row in the tenant if it has none: a membership, or a
    pending invitation while another workspace holds its active row. Bills
    nothing, so the caller owns the seat.

    Returns whether the new row is active, or None when the address had one."""
    normalized_email = email.lower()
    existing = db_session.get(
        UserTenantMapping, (normalized_email, tenant_id), with_for_update=True
    )
    if existing is not None:
        return None

    def insert(active: bool) -> None:
        with db_session.begin_nested():
            db_session.add(
                UserTenantMapping(
                    email=normalized_email, tenant_id=tenant_id, active=active
                )
            )

    if _is_address_active_elsewhere(db_session, normalized_email, tenant_id):
        insert(active=False)
        return False
    try:
        insert(active=True)
    except IntegrityError as e:
        # Another workspace took the address between the check and the insert.
        if not is_unique_violation(e, "uq_user_active_email_idx"):
            raise
        insert(active=False)
        return False
    return True


def _links_another_identity(
    db_session: Session,
    emails: Sequence[str],
    tenant_id: str,
    oauth_identities: Sequence[tuple[str, str]],
) -> bool:
    """Whether a row of the tenant under one of ``emails`` links a subject
    that is not in ``oauth_identities``. Such a row had another holder."""
    foreign_subject = select(UserTenantMappingOAuthAccount.account_id).where(
        UserTenantMappingOAuthAccount.tenant_id == tenant_id,
        UserTenantMappingOAuthAccount.email.in_(emails),
    )
    identities = list(dict.fromkeys(oauth_identities))
    if identities:
        foreign_subject = foreign_subject.where(
            ~tuple_(
                UserTenantMappingOAuthAccount.oauth_name,
                UserTenantMappingOAuthAccount.account_id,
            ).in_(identities)
        )
    return db_session.scalar(foreign_subject.limit(1)) is not None


def move_tenant_row__no_commit(
    db_session: Session,
    previous_email: str,
    new_email: str,
    tenant_id: str,
    oauth_identities: Sequence[tuple[str, str]],
) -> bool:
    """Move the tenant's membership row to the address its user was renamed
    to. A row under the new address takes over the membership. An address that
    is active in another workspace gets the row as a pending invitation.
    Returns whether a row moved.

    ``oauth_identities`` are the renamed user's subjects. Raises
    ``OnyxError(CONFLICT)`` when either row links any other subject: the
    address had another holder, and the move would hand that person's login to
    this user."""
    normalized_previous = previous_email.lower()
    normalized_new = new_email.lower()
    if normalized_previous == normalized_new:
        return False

    source = db_session.get(
        UserTenantMapping, (normalized_previous, tenant_id), with_for_update=True
    )
    if source is None:
        logger.info("No mapping row to move in tenant %s", tenant_id)
        return False
    destination = db_session.get(
        UserTenantMapping, (normalized_new, tenant_id), with_for_update=True
    )

    if _links_another_identity(
        db_session, [normalized_previous, normalized_new], tenant_id, oauth_identities
    ):
        raise OnyxError(
            OnyxErrorCode.CONFLICT,
            "The address is linked to another identity in this workspace.",
        )

    def move(can_be_active: bool) -> None:
        with db_session.begin_nested():
            if destination is None:
                source.active = source.active and can_be_active
                source.email = normalized_new
                return
            # Move the links before the source row is deleted, or ON DELETE
            # CASCADE takes them with it.
            db_session.execute(
                update(UserTenantMappingOAuthAccount)
                .where(
                    UserTenantMappingOAuthAccount.email == normalized_previous,
                    UserTenantMappingOAuthAccount.tenant_id == tenant_id,
                )
                .values(email=normalized_new)
            )
            destination.active = can_be_active and (destination.active or source.active)
            db_session.delete(source)

    can_be_active = not _is_address_active_elsewhere(
        db_session, normalized_new, tenant_id
    )
    if can_be_active:
        try:
            move(can_be_active=True)
            return True
        except IntegrityError as e:
            # Another workspace took the address between the check and the move.
            if not is_unique_violation(e, "uq_user_active_email_idx"):
                raise
    logger.warning(
        "Renamed address is active in another workspace, moving the "
        "tenant %s mapping as a pending invitation",
        tenant_id,
    )
    move(can_be_active=False)
    return True


def leave_tenant__no_commit(
    db_session: Session,
    email: str,
    tenant_id: str,
    oauth_identities: Sequence[tuple[str, str]],
) -> None:
    """Delete the address's row in the tenant, and its subject links with it.

    ``oauth_identities`` are the leaving user's subjects. A row that links any
    other subject stays: the address had another holder, and the delete would
    take that person's login with it."""
    normalized_email = email.lower()
    row = db_session.get(
        UserTenantMapping, (normalized_email, tenant_id), with_for_update=True
    )
    if row is None:
        logger.warning("No tenant mapping to remove: tenant=%s", tenant_id)
        return
    if _links_another_identity(
        db_session, [normalized_email], tenant_id, oauth_identities
    ):
        logger.warning(
            "Tenant mapping links another identity, leaving it: tenant=%s", tenant_id
        )
        return
    db_session.delete(row)
    db_session.flush()


def remove_users_from_tenant(emails: list[str], tenant_id: str) -> None:
    normalized_emails = [email.lower() for email in emails]
    with get_catalog_session() as db_session:
        try:
            mappings_to_delete = (
                db_session.query(UserTenantMapping)
                .filter(
                    UserTenantMapping.email.in_(normalized_emails),
                    UserTenantMapping.tenant_id == tenant_id,
                )
                .all()
            )

            for mapping in mappings_to_delete:
                db_session.delete(mapping)

            db_session.commit()
        except Exception as e:
            logger.exception(
                "Failed to remove users from tenant %s: %s", tenant_id, str(e)
            )
            db_session.rollback()


def delete_user_tenant_mappings__no_commit(db_session: Session, tenant_id: str) -> None:
    db_session.query(UserTenantMapping).filter(
        UserTenantMapping.tenant_id == tenant_id
    ).delete()


def remove_all_users_from_tenant(tenant_id: str) -> None:
    with get_catalog_session() as db_session:
        delete_user_tenant_mappings__no_commit(db_session, tenant_id)
        db_session.commit()


def remove_invited_user_from_tenant(email: str, tenant_id: str) -> None:
    """Delete the address's invitation to the tenant. An invitation holds no
    seat, so nothing is given back. A member who has signed up keeps the row."""
    normalized_email = email.lower()
    with (
        get_catalog_session() as db_session,
        get_session_with_tenant(tenant_id=tenant_id) as tenant_session,
    ):
        # A sign-up holds this lock while it adds the user, so the check
        # below cannot miss one.
        acquire_seat_lock(db_session, tenant_id)
        row = db_session.get(
            UserTenantMapping, (normalized_email, tenant_id), with_for_update=True
        )
        if row is None:
            return
        has_signed_up = tenant_session.scalar(
            # User.id is mistyped by ty, breaking the select() overload match.
            select(User.id).where(  # ty: ignore[no-matching-overload]
                User.email == normalized_email
            )
        )
        # The admin's list of invitations can be older than the sign-up.
        if row.active and has_signed_up is not None:
            logger.warning(
                "Not removing a member as an invitation: tenant=%s", tenant_id
            )
            return
        db_session.delete(row)
        db_session.commit()


def approve_user_invite(email: str, tenant_id: str) -> None:
    """
    Approve a user invite to a tenant.
    This makes the user active in this tenant and inactive everywhere else.

    Bills the seat that the member holds from now on, and raises ``OnyxError``
    when it cannot be billed.
    """
    from ee.onyx.server.scim.tenant_membership import bill_accepted_seat

    email = email.lower()
    with get_catalog_session() as db_session:
        # Before the row locks, as in every seat write.
        acquire_seat_lock(db_session, tenant_id)
        existing_mappings = (
            db_session.query(UserTenantMapping)
            .filter(UserTenantMapping.email == email)
            .with_for_update()
            .all()
        )
        destination = next(
            (
                candidate
                for candidate in existing_mappings
                if candidate.tenant_id == tenant_id
            ),
            None,
        )
        # Approving by email address proves nothing about identity, since that
        # address may have been reassigned. Rival rows are deactivated rather than
        # deleted so their owner's subject links are not cascaded away.
        for mapping in existing_mappings:
            if mapping is not destination:
                mapping.active = False

        # uq_user_active_email_idx is immediate, so free the email address
        # before this tenant's row becomes active.
        db_session.flush()
        was_member = destination is not None and destination.active
        if destination is None:
            destination = UserTenantMapping(
                email=email,
                tenant_id=tenant_id,
                active=True,
            )
            db_session.add(destination)
        else:
            destination.active = True
        if not was_member:
            bill_accepted_seat(tenant_id, email)
        db_session.commit()

    # Consume the pending request. It is stored as the requester typed it, so an
    # exact match would leave a stale entry behind to authorize a later move.
    pending_users = get_pending_users()
    remaining_pending = [
        pending for pending in pending_users if pending.lower() != email
    ]
    if len(remaining_pending) != len(pending_users):
        write_pending_users(remaining_pending)

    invited_users = get_invited_users()
    if email not in invited_users:
        invited_users.append(email)
        write_invited_users(invited_users)


def accept_user_invite(
    email: str,
    tenant_id: str,
    oauth_identities: Sequence[tuple[str, str]] = (),
) -> None:
    """Activate this user's invitation and retire their other memberships.

    ``oauth_identities`` are the ``(oauth_name, account_id)`` subjects the caller
    authenticated as. Only rows those already link to are provably this
    identity's, since an address may have been reassigned.

    Bills the seat that the member holds from now on. When it cannot be
    billed this raises ``OnyxError`` and the invitation stays pending.
    """
    from ee.onyx.server.scim.tenant_membership import bill_accepted_seat

    email = email.lower()
    identities = list(dict.fromkeys(oauth_identities))
    ownership_filter = UserTenantMapping.email == email
    if identities:
        ownership_filter = or_(
            ownership_filter,
            _association_ownership_filter(identities),
        )

    with get_catalog_session() as db_session:
        try:
            # Before the row locks, as in every seat write. A second acceptance
            # of the same invitation waits here and then finds it accepted.
            acquire_seat_lock(db_session, tenant_id)
            mappings = (
                db_session.query(UserTenantMapping)
                .filter(ownership_filter)
                .with_for_update()
                .all()
            )
            mapping = next(
                (
                    candidate
                    for candidate in mappings
                    if candidate.email == email
                    and candidate.tenant_id == tenant_id
                    and not candidate.active
                ),
                None,
            )

            if mapping:
                presented_links = (
                    db_session.execute(
                        select(
                            UserTenantMappingOAuthAccount.oauth_name,
                            UserTenantMappingOAuthAccount.account_id,
                            UserTenantMappingOAuthAccount.email,
                            UserTenantMappingOAuthAccount.tenant_id,
                        ).where(
                            tuple_(
                                UserTenantMappingOAuthAccount.oauth_name,
                                UserTenantMappingOAuthAccount.account_id,
                            ).in_(identities)
                        )
                    ).all()
                    if identities
                    else []
                )
                linked_identities = {
                    (oauth_name, account_id)
                    for oauth_name, account_id, _, _ in presented_links
                }
                # Rows this login's OAuth subjects are already linked to. Matching
                # on the email address alone would also catch rows belonging to
                # whoever held that address before this user.
                owned_mapping_keys = {
                    (owner_email, owner_tenant_id)
                    for _, _, owner_email, owner_tenant_id in presented_links
                } - {(mapping.email, mapping.tenant_id)}
                # The owned row is deleted below, so all of its links move
                # first or ON DELETE CASCADE takes the providers not presented.
                association_accounts = (
                    db_session.query(UserTenantMappingOAuthAccount)
                    .filter(
                        tuple_(
                            UserTenantMappingOAuthAccount.email,
                            UserTenantMappingOAuthAccount.tenant_id,
                        ).in_(list(owned_mapping_keys))
                    )
                    .with_for_update()
                    .all()
                    if owned_mapping_keys
                    else []
                )
                for account in association_accounts:
                    account.email = mapping.email
                    account.tenant_id = mapping.tenant_id

                db_session.add_all(
                    [
                        UserTenantMappingOAuthAccount(
                            oauth_name=oauth_name,
                            account_id=account_id,
                            email=mapping.email,
                            tenant_id=mapping.tenant_id,
                        )
                        for oauth_name, account_id in identities
                        if (oauth_name, account_id) not in linked_identities
                    ]
                )
                db_session.flush()

                for candidate in mappings:
                    if candidate is mapping or not candidate.active:
                        continue
                    # One active row per email address, so a rival yields. A row
                    # this user does not own is only deactivated, because its
                    # OAuth subject links belong to that address's previous holder.
                    if (candidate.email, candidate.tenant_id) in owned_mapping_keys:
                        db_session.delete(candidate)
                    else:
                        candidate.active = False

                # uq_user_active_email_idx is immediate, so free the email
                # address before the destination becomes active.
                db_session.flush()
                mapping.active = True
                bill_accepted_seat(tenant_id, email)
                db_session.commit()
                logger.info(
                    "User %s accepted invitation to tenant %s", email, tenant_id
                )
            else:
                logger.warning(
                    "No invitation found for user %s in tenant %s", email, tenant_id
                )

        except OnyxError:
            # The seat was refused. The caller reports it as it is.
            db_session.rollback()
            raise
        except Exception as e:
            db_session.rollback()
            logger.exception(
                "Failed to accept invitation for user %s to tenant %s: %s",
                email,
                tenant_id,
                str(e),
            )
            raise

    # Remove from invited users list since they've accepted
    token = CURRENT_TENANT_ID_CONTEXTVAR.set(tenant_id)
    try:
        invited_users = get_invited_users()
        if email in invited_users:
            invited_users.remove(email)
            write_invited_users(invited_users)
            logger.info("Removed %s from invited users list after acceptance", email)
    finally:
        CURRENT_TENANT_ID_CONTEXTVAR.reset(token)


def accept_sole_invitation(email: str, tenant_id: str) -> bool:
    """Accept the address's only pending invitation, for a sign-in that
    ``get_tenant_id_for_email`` resolved to it. Returns whether the address is
    a member of the tenant afterwards.

    Bills the seat that the member holds from now on, so it runs after the
    credentials were checked. When the seat cannot be billed this raises
    ``OnyxError`` and the invitation stays pending.
    """
    if not MULTI_TENANT:
        return False

    from ee.onyx.server.scim.tenant_membership import bill_accepted_seat

    with get_catalog_session() as db_session:
        # Before the row lock, as in every seat write. A second sign-in waits
        # here and then finds the invitation accepted.
        acquire_seat_lock(db_session, tenant_id)
        mappings = (
            db_session.query(UserTenantMapping)
            .filter(UserTenantMapping.email == email.lower())
            .with_for_update()
            .all()
        )
        # An address with a membership, or with a choice of invitations, has
        # nothing that a sign-in alone accepts.
        if len(mappings) != 1 or mappings[0].tenant_id != tenant_id:
            return False
        if not mappings[0].active:
            mappings[0].active = True
            bill_accepted_seat(tenant_id, email)
            db_session.commit()
    return True


def deny_user_invite(email: str, tenant_id: str) -> None:
    """
    Deny an invitation to join a tenant.
    This removes the user's mapping to the tenant.
    """
    email = email.lower()
    with get_catalog_session() as db_session:
        # Delete the mapping for this user and tenant
        result = (
            db_session.query(UserTenantMapping)
            .filter(
                UserTenantMapping.email == email,
                UserTenantMapping.tenant_id == tenant_id,
                UserTenantMapping.active == False,  # noqa: E712
            )
            .delete()
        )

        db_session.commit()
        if result:
            logger.info("User %s denied invitation to tenant %s", email, tenant_id)
        else:
            logger.warning(
                "No invitation found for user %s in tenant %s", email, tenant_id
            )
    token = CURRENT_TENANT_ID_CONTEXTVAR.set(tenant_id)
    try:
        pending_users = get_invited_users()
        if email in pending_users:
            pending_users.remove(email)
            write_invited_users(pending_users)
    finally:
        CURRENT_TENANT_ID_CONTEXTVAR.reset(token)


def has_tenant_mapping(email: str, tenant_id: str) -> bool:
    """True if the address is invited to the tenant or is already a member."""
    with get_catalog_session() as db_session:
        found = db_session.scalar(
            select(UserTenantMapping.tenant_id).where(
                UserTenantMapping.email == email.lower(),
                UserTenantMapping.tenant_id == tenant_id,
            )
        )
    return found is not None


def get_tenant_mapping_emails(
    tenant_id: str, include_inactive: bool = False
) -> set[str]:
    """The addresses of the tenant's members.

    This includes people who accepted an invite but have not signed in yet.
    It leaves out people who left for another tenant, unless
    ``include_inactive`` asks for every row."""
    from onyx.configs.constants import ANONYMOUS_USER_EMAIL

    conditions = [
        UserTenantMapping.tenant_id == tenant_id,
        UserTenantMapping.email != ANONYMOUS_USER_EMAIL,
    ]
    if not include_inactive:
        conditions.append(UserTenantMapping.active == True)  # noqa: E712
    with get_catalog_session() as db_session:
        rows = db_session.query(UserTenantMapping.email).filter(*conditions).all()
    return {email.lower() for (email,) in rows}


def get_tenant_count(tenant_id: str) -> int:
    """
    Get the number of active users for this tenant. This is the number of
    seats that the tenant holds, and what it is billed for.

    A user counts toward the seat count if:
    1. They have an active mapping to this tenant (UserTenantMapping.active == True)
    2. AND the User is active (User.is_active == True)
    3. AND the User is not the anonymous system user

    An invited address has no user until it signs up, so an invitation holds
    no seat.

    TODO: Exclude API key dummy users from seat counting. API keys create
    users with emails like `__DANSWER_API_KEY_*` that should not count toward
    seat limits. See: https://linear.app/onyx-app/issue/ENG-3518
    """
    with get_catalog_session() as catalog_session:
        emails = _active_member_emails(catalog_session, tenant_id)

    with get_session_with_tenant(tenant_id=tenant_id) as tenant_session:
        return _count_active_users(tenant_session, emails)


def count_tenant_seats(
    catalog_session: Session, tenant_session: Session, tenant_id: str
) -> int:
    """``get_tenant_count`` as the two transactions see it, so it includes
    what they have written and not yet committed."""
    return _count_active_users(
        tenant_session, _active_member_emails(catalog_session, tenant_id)
    )


def count_seats_with_writes(tenant_session: Session, tenant_id: str) -> int:
    """``get_tenant_count`` with what ``tenant_session`` has written and not
    yet committed."""
    with get_catalog_session() as catalog_session:
        emails = _active_member_emails(catalog_session, tenant_id)
    return _count_active_users(tenant_session, emails)


def member_user_is_active(
    tenant_session: Session, tenant_id: str, email: str
) -> bool | None:
    """Whether the user of a member of the tenant is active, or None when the
    address has no user or no membership. Only an active one holds a seat.
    Locks the user row, so the answer stands until ``tenant_session``
    commits."""
    is_active = tenant_session.scalar(
        # User.is_active is mistyped by ty, breaking the select() overload match.
        select(User.is_active)  # ty: ignore[no-matching-overload]
        .where(User.email == email.lower())
        .with_for_update()
    )
    if is_active is None or not is_active_member(tenant_id, email):
        return None
    return is_active


def has_deactivated_user(tenant_id: str, email: str) -> bool:
    """Whether the address has a user in the tenant that is deactivated."""
    with get_session_with_tenant(tenant_id=tenant_id) as tenant_session:
        is_active = tenant_session.scalar(
            # User.is_active is mistyped by ty, breaking the select() overload match.
            select(User.is_active).where(  # ty: ignore[no-matching-overload]
                User.email == email.lower()
            )
        )
    return is_active is False


def _active_member_emails(catalog_session: Session, tenant_id: str) -> list[str]:
    from onyx.configs.constants import ANONYMOUS_USER_EMAIL

    return list(
        catalog_session.scalars(
            select(UserTenantMapping.email).where(
                UserTenantMapping.tenant_id == tenant_id,
                UserTenantMapping.active == True,  # noqa: E712
                UserTenantMapping.email != ANONYMOUS_USER_EMAIL,
            )
        )
    )


def _count_active_users(tenant_session: Session, emails: list[str]) -> int:
    if not emails:
        return 0
    return (
        tenant_session.scalar(
            select(func.count())
            .select_from(User)
            .where(
                User.email.in_(emails),  # ty: ignore[unresolved-attribute]
                User.is_active.is_(True),  # ty: ignore[unresolved-attribute]
            )
        )
        or 0
    )


def get_tenant_invitation(email: str) -> TenantSnapshot | None:
    """
    Get the first tenant invitation for this user
    """
    email = email.lower()
    with get_catalog_session() as db_session:
        # Get the first tenant invitation for this user
        invitation = (
            db_session.query(UserTenantMapping)
            .filter(
                UserTenantMapping.email == email,
                UserTenantMapping.active == False,  # noqa: E712
            )
            .first()
        )

        if invitation:
            user_count = (
                db_session.query(UserTenantMapping)
                .filter(
                    UserTenantMapping.tenant_id == invitation.tenant_id,
                    UserTenantMapping.active == True,  # noqa: E712
                )
                .count()
            )
            return TenantSnapshot(
                tenant_id=invitation.tenant_id, number_of_users=user_count
            )

        return None
