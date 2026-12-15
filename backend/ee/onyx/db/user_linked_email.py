from collections.abc import Iterable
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


def _address_lock_key(email: str) -> str:
    return f"address:{email.lower()}"


def _lock_linked_email_keys(
    executor: Connection | Session, keys: Iterable[str]
) -> None:
    """Serialize writers of the same addresses, or of the same user's links,
    until the transaction ends. Each then sees the other's committed rows.
    Sorted, so writers that lock several keys cannot deadlock."""
    for key in sorted(set(keys)):
        executor.execute(
            select(
                func.pg_advisory_xact_lock(
                    func.hashtextextended(f"{_LOCK_KEY_PREFIX}{key}", 0)
                )
            )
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
) -> None:
    """Make `emails` the user's links from `source`. Skips an address that a
    non-placeholder account signs in with or that another user already links."""
    normalized_emails = (email.strip().lower() for email in emails)
    wanted_emails = {email for email in normalized_emails if email}
    _lock_linked_email_keys(
        db_session,
        [
            f"user:{user_id}:{source.value}",
            *(_address_lock_key(email) for email in wanted_emails),
        ],
    )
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
        return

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
    held_elsewhere = db_session.scalars(
        select(UserLinkedEmail.email).where(
            UserLinkedEmail.email.in_(linkable_emails),
            UserLinkedEmail.user_id != user_id,
        )
    ).all()
    if held_elsewhere:
        logger.warning(
            "Skipped linking %s to user %s: already linked to another user",
            sorted(held_elsewhere),
            user_id,
        )
