"""Reads and writes for the agents a user has pinned to their sidebar.

Pins used to live in a `pinned_assistants` JSONB array on `user`, which bought
ordering-by-position and nothing else. It had no referential integrity, so a
deleted agent left a dangling id, and the write path validated nothing at all.
They are rows now, with the ordering the array carried by position moved into
`display_order`.
"""

from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.models import User, User__PinnedPersona
from onyx.db.persona import user_can_access_persona
from onyx.db.persona_access import (
    lock_user_agent_choices__no_commit,
    write_persona_preferences__no_commit,
)
from onyx.utils.logger import setup_logger

logger = setup_logger()


def get_pinned_persona_ids(db_session: Session, user_id: UUID) -> list[int]:
    """The user's pinned agent ids, in the order they should be shown."""
    return list(
        db_session.scalars(
            select(User__PinnedPersona.persona_id)
            .where(User__PinnedPersona.user_id == user_id)
            .order_by(User__PinnedPersona.display_order.asc())
        ).all()
    )


def set_pinned_personas(
    db_session: Session,
    user: User,
    persona_ids: list[int],
) -> None:
    """Replace the user's pins with `persona_ids`, in the order given.

    Ids the user cannot access are dropped rather than rejected. A foreign key
    stops a *nonexistent* agent from being pinned but says nothing about
    authorization, and the two failures are not worth distinguishing to a
    caller: both mean "that is not yours to pin". Duplicates collapse to their
    first position.

    The built-in Assistant is dropped: the sidebar never renders id 0, so the
    row would be invisible to the user.

    A new pin also adds the agent.
    """
    lock_user_agent_choices__no_commit(user.id, db_session)
    seen: set[int] = set()
    accepted: list[int] = []
    for persona_id in persona_ids:
        if persona_id in seen:
            continue
        seen.add(persona_id)
        if persona_id == DEFAULT_PERSONA_ID:
            logger.warning(
                "Ignoring pin of the built-in Assistant for user %s: never rendered",
                user.id,
            )
            continue
        if not user_can_access_persona(
            db_session=db_session, persona_id=persona_id, user=user
        ):
            logger.warning(
                "Ignoring pin of persona %s for user %s: no access",
                persona_id,
                user.id,
            )
            continue
        accepted.append(persona_id)

    already_pinned = set(get_pinned_persona_ids(db_session, user.id))
    write_persona_preferences__no_commit(
        user.id,
        [persona_id for persona_id in accepted if persona_id not in already_pinned],
        True,
        db_session,
    )
    db_session.execute(
        delete(User__PinnedPersona).where(User__PinnedPersona.user_id == user.id)
    )
    db_session.add_all(
        [
            User__PinnedPersona(
                user_id=user.id,
                persona_id=persona_id,
                display_order=order,
            )
            for order, persona_id in enumerate(accepted)
        ]
    )
    db_session.commit()
