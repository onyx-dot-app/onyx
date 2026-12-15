from collections.abc import Iterable, Sequence
from uuid import UUID

from sqlalchemy import Connection, delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from onyx.db.enums import AccountType, LinkedEmailSource
from onyx.db.models import User, UserLinkedEmail
from onyx.utils.logger import setup_logger

logger = setup_logger()

_LOCK_KEY_PREFIX = "user_linked_email:"


def fetch_linked_emails(db_session: Session, user_id: UUID) -> list[str]:
    return list(
        db_session.scalars(
            select(UserLinkedEmail.email).where(UserLinkedEmail.user_id == user_id)
        )
    )


def fetch_linked_email_rows(
    db_session: Session, user_id: UUID
) -> Sequence[UserLinkedEmail]:
    return db_session.scalars(
        select(UserLinkedEmail)
        .where(UserLinkedEmail.user_id == user_id)
        .order_by(UserLinkedEmail.email)
    ).all()


def _address_lock_key(email: str) -> str:
    return f"address:{email.lower()}"


def _lock_linked_email_keys(
    executor: Connection | Session, keys: Iterable[str]
) -> None:
    """Serialize writers of the same addresses, or of the same user's links,
    until the transaction ends. Each then sees the other's committed rows.
    Sorted, so writers that lock several keys in one call cannot deadlock."""
    for key in sorted(set(keys)):
        executor.execute(
            select(
                func.pg_advisory_xact_lock(
                    func.hashtextextended(f"{_LOCK_KEY_PREFIX}{key}", 0)
                )
            )
        )


def _normalize_emails(emails: Iterable[str]) -> set[str]:
    normalized_emails = (email.strip().lower() for email in emails)
    return {email for email in normalized_emails if email}


def _lock_links__no_commit(
    db_session: Session,
    user_ids: Iterable[UUID],
    source: LinkedEmailSource,
    wanted_emails: set[str],
) -> None:
    """Lock the users' links from `source`, then in one sorted batch every
    address the write adds or deletes. Another writer of those addresses then
    cannot hold the rows while it waits, and cannot hold one this waits for."""
    user_ids = list(user_ids)
    _lock_linked_email_keys(
        db_session, (f"user:{user_id}:{source.value}" for user_id in user_ids)
    )
    current_emails = db_session.scalars(
        select(UserLinkedEmail.email).where(
            UserLinkedEmail.user_id.in_(user_ids),
            UserLinkedEmail.source == source,
        )
    )
    _lock_linked_email_keys(
        db_session,
        (_address_lock_key(email) for email in wanted_emails.union(current_emails)),
    )


def release_linked_email_claim(target: User, connection: Connection) -> None:
    """An account that signs in with an address claims it from any user that
    links it. A placeholder does not: permission sync makes one for every
    address it cannot match, linked ones included."""
    if target.account_type == AccountType.EXT_PERM_USER:
        return
    _lock_linked_email_keys(connection, [_address_lock_key(target.email)])
    connection.execute(
        delete(UserLinkedEmail).where(UserLinkedEmail.email == target.email.lower())
    )


def replace_linked_emails__no_commit(
    db_session: Session,
    user_id: UUID,
    source: LinkedEmailSource,
    emails: Iterable[str],
) -> set[str]:
    """Make `emails` the user's links from `source`, and return the ones linked
    to the user now. Skips an address that a non-placeholder account signs in
    with or that another user already links."""
    wanted_emails = _normalize_emails(emails)
    _lock_links__no_commit(db_session, [user_id], source, wanted_emails)
    login_email_owners = db_session.execute(
        select(func.lower(User.email), User.id).where(  # ty: ignore[no-matching-overload]
            func.lower(User.email).in_(wanted_emails),
            User.account_type != AccountType.EXT_PERM_USER,
        )
    ).all()
    other_login_emails = sorted(
        email for email, owner_id in login_email_owners if owner_id != user_id
    )
    if other_login_emails:
        logger.warning(
            "Skipped linking %s to user %s: another account signs in with it",
            other_login_emails,
            user_id,
        )
    linkable_emails = wanted_emails - {email for email, _ in login_email_owners}

    db_session.execute(
        delete(UserLinkedEmail).where(
            UserLinkedEmail.user_id == user_id,
            UserLinkedEmail.source == source,
            UserLinkedEmail.email.not_in(linkable_emails),
        )
    )
    if not linkable_emails:
        return set()

    db_session.execute(
        pg_insert(UserLinkedEmail)
        .values(
            [
                {"email": email, "user_id": user_id, "source": source}
                for email in linkable_emails
            ]
        )
        .on_conflict_do_nothing(index_elements=["email"])
    )
    linked_emails = set(
        db_session.scalars(
            select(UserLinkedEmail.email).where(
                UserLinkedEmail.email.in_(linkable_emails),
                UserLinkedEmail.user_id == user_id,
            )
        )
    )
    held_elsewhere = linkable_emails - linked_emails
    if held_elsewhere:
        logger.warning(
            "Skipped linking %s to user %s: already linked to another user",
            sorted(held_elsewhere),
            user_id,
        )
    return linked_emails


def move_linked_emails__no_commit(
    db_session: Session,
    from_user_id: UUID,
    to_user_id: UUID,
    source: LinkedEmailSource,
    emails: Iterable[str],
) -> None:
    """Clear one user's links from `source` and give `emails` to another."""
    wanted_emails = _normalize_emails(emails)
    # Both writes' locks up front. Taking them per write could deadlock.
    _lock_links__no_commit(
        db_session, [from_user_id, to_user_id], source, wanted_emails
    )
    replace_linked_emails__no_commit(db_session, from_user_id, source, [])
    replace_linked_emails__no_commit(db_session, to_user_id, source, wanted_emails)
