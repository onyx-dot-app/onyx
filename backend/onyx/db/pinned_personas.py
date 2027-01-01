"""Reads and writes for the agents a user has pinned to their sidebar.

Pins used to live in a `pinned_assistants` JSONB array on `user`, which bought
ordering-by-position and nothing else. It had no referential integrity, so a
deleted agent left a dangling id, and the write path validated nothing at all.
They are rows now, with the ordering the array carried by position moved into
`display_order`.
"""

from uuid import UUID

from sqlalchemy import delete, exists, or_, select
from sqlalchemy.orm import Session

from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.models import (
    ChatSession,
    User,
    User__PinnedPersona,
    UserPersonaPreference,
)
from onyx.db.persona import user_can_access_persona
from onyx.db.persona_access import (
    load_user_persona_states,
    lock_user_agent_choices__no_commit,
    write_persona_preferences__no_commit,
)
from onyx.skills.naming import MENTIONED_AGENT_PREFIX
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


def has_used_or_pinned_agent(db_session: Session, user_id: UUID) -> bool:
    """Whether the user pinned an agent, started a chat with one other than the
    built-in Assistant, or named one with `@`. An agent that Onyx called by itself
    does not count."""
    return bool(
        db_session.scalar(
            select(
                or_(
                    exists().where(User__PinnedPersona.user_id == user_id),
                    exists().where(
                        ChatSession.user_id == user_id,
                        ChatSession.onyxbot_flow.is_(False),
                        or_(
                            ChatSession.spawned_by_message_id.is_(None),
                            ChatSession.agent_type.startswith(MENTIONED_AGENT_PREFIX),
                        ),
                        ChatSession.persona_id != DEFAULT_PERSONA_ID,
                    ),
                )
            )
        )
    )


def set_pinned_personas(
    db_session: Session,
    user: User,
    persona_ids: list[int],
) -> list[int]:
    """Replace the user's pins with `persona_ids`, in the order given, and
    return the saved pins.

    Ids the user cannot access are dropped rather than rejected. A foreign key
    stops a *nonexistent* agent from being pinned but says nothing about
    authorization, and the two failures are not worth distinguishing to a
    caller: both mean "that is not yours to pin". Duplicates collapse to their
    first position.

    The built-in Assistant is dropped: the sidebar never renders id 0, so the
    row would be invisible to the user.

    A new pin also adds the agent, unless the user disabled it.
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
    new_pins = [p for p in accepted if p not in already_pinned]
    # A list sent before a Disable must not bring the agent back; to pin a
    # disabled agent, the client adds it first.
    # Only an agent that is still off: a saved Disable stays when an admin
    # later makes the agent Required.
    turned_off = set(
        db_session.scalars(
            select(UserPersonaPreference.persona_id).where(
                UserPersonaPreference.user_id == user.id,
                UserPersonaPreference.persona_id.in_(new_pins),
                UserPersonaPreference.enabled.is_(False),
            )
        )
    )
    disabled = (
        {
            state.persona_id
            for state in load_user_persona_states(user.id, db_session, turned_off)
            if not state.active
        }
        if turned_off
        else set()
    )
    accepted = [p for p in accepted if p not in disabled]
    write_persona_preferences__no_commit(
        user.id, [p for p in new_pins if p not in disabled], True, db_session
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
    return accepted
