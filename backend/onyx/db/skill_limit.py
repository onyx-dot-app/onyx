"""The per-user skill limit check on the acting user's own writes.

A user's own write (turning a skill on, an upload or import, a new version of
a skill they run) may not move them from within the limits in
``onyx.skills.limits`` to past them. A user who is already past them is not
refused. Writes that change what other users get (settings, shares,
publishing, membership) are not checked: the run-time limit, the "did not
load" notice and the admin list cover those users.
"""

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.db.models import User
from onyx.db.plugin_access import (
    UserPluginState,
    active_skill_user,
    load_user_plugin_states,
    users_with_usage_past,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.skills import limits
from onyx.skills.built_in import built_in_skills_usage
from onyx.skills.models import SkillLimitRefusal, SkillUsage, UserPastWriteLimit
from onyx.skills.naming import name_custom_skills

_MB = 1024 * 1024


def lock_user_skill_preferences(user_id: UUID, db_session: Session) -> None:
    """Serialize one user's skill writes on the user row, without blocking the
    foreign-key reads of sharing writes."""
    db_session.execute(
        select(User.__table__.c.id)
        .where(User.__table__.c.id == user_id)
        .with_for_update(key_share=True)
    )


def skill_limit_error(usage: SkillUsage) -> OnyxError:
    """413 with ``skill_limit``: the user's usage after the write, and the
    limits."""
    detail = (
        f"This would put your skills at {usage.bytes / _MB:.1f} MB in "
        f"{usage.files:,} files. The limit is "
        f"{limits.SKILL_WRITE_MAX_BYTES // _MB} MB and "
        f"{limits.SKILL_WRITE_MAX_FILES:,} files."
    )
    refusal = SkillLimitRefusal(
        usage=usage,
        max_bytes=limits.SKILL_WRITE_MAX_BYTES,
        max_files=limits.SKILL_WRITE_MAX_FILES,
    )
    return OnyxError(
        OnyxErrorCode.SKILL_LIMIT_EXCEEDED,
        detail,
        extra={"skill_limit": refusal.model_dump(mode="json")},
    )


def skill_usage_by_user(states: Iterable[UserPluginState]) -> dict[UUID, SkillUsage]:
    """Usage of the plugins each user can run. A plugin none of whose skills
    loads, because other skills keep their names (``name_custom_skills``),
    does not count. A version with no recorded size counts as 0. Built-in
    skills are not plugins and are not counted."""
    by_user: dict[UUID, list[UserPluginState]] = {}
    for state in states:
        if state.can_run:
            by_user.setdefault(state.user_id, []).append(state)
    usage: dict[UUID, SkillUsage] = {}
    for user_id, user_states in by_user.items():
        loaded = {
            plugin_id for plugin_id, _ in name_custom_skills(user_states).addresses
        }
        usage[user_id] = sum(
            (
                state.usage or SkillUsage()
                for state in user_states
                if state.plugin_id in loaded
            ),
            SkillUsage(),
        )
    return usage


def _usage(users: Iterable[UUID], db_session: Session) -> dict[UUID, SkillUsage]:
    return skill_usage_by_user(
        load_user_plugin_states(users, db_session, runnable_only=True)
    )


@contextmanager
def check_skill_limit(db_session: Session, user_id: UUID) -> Iterator[None]:
    """Refuse with 413 when the user's own write in the block moves them past
    the write limit. Holds the user's lock, so two writes of one user check
    one at a time. Compares whole totals: a write can change which plugin
    keeps a skill name, and so the usage of plugins it does not touch."""
    lock_user_skill_preferences(user_id, db_session)
    db_session.flush()
    before = _usage([user_id], db_session).get(user_id, SkillUsage())
    yield
    db_session.flush()
    after = _usage([user_id], db_session).get(user_id, SkillUsage())
    if not after.grew_from(before):
        return
    built_ins = built_in_skills_usage()
    total_after = after + built_ins
    if limits.is_over_write_limit(total_after) and not limits.is_over_write_limit(
        before + built_ins
    ):
        raise skill_limit_error(total_after)


# --- Users past the write limit ------------------------------------------------


def users_past_write_limit(db_session: Session) -> list[UserPastWriteLimit]:
    """Active users past the write limit (500 MB or 5,000 files), largest
    first."""
    room = (
        SkillUsage(
            bytes=limits.SKILL_WRITE_MAX_BYTES, files=limits.SKILL_WRITE_MAX_FILES
        )
        - built_in_skills_usage()
    )
    candidates = list(
        db_session.scalars(users_with_usage_past(active_skill_user(), room))
    )
    over = {
        user_id: total
        for user_id, usage in _usage(candidates, db_session).items()
        if limits.is_over_write_limit(total := usage + built_in_skills_usage())
    }
    if not over:
        return []
    user = User.__table__.c
    rows = db_session.execute(select(user.id, user.email).where(user.id.in_(over)))
    return sorted(
        (
            UserPastWriteLimit(
                user_id=user_id,
                email=email,
                usage=over[user_id],
            )
            for user_id, email in rows
        ),
        key=lambda item: (-item.usage.bytes, item.email),
    )
