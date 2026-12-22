"""The sites that the sandbox browser uses without asking: the user's list,
and in an automation run's chat also the automation's list."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.db.models import ChatSession, UserPreferences
from onyx.db.scheduled_task import get_run_of_chat_session
from onyx.db.user_preferences import upsert_user_preferences__no_commit


def get_browser_allowed_sites(db_session: Session, chat_session_id: UUID) -> set[str]:
    """The allowed sites of the chat's owner, and of the automation whose run
    made the chat."""
    user_id = db_session.scalar(
        select(ChatSession.user_id).where(ChatSession.id == chat_session_id)
    )
    if user_id is None:
        return set()
    sites = set(
        db_session.scalar(
            select(UserPreferences.browser_allowed_sites).where(
                UserPreferences.user_id == user_id
            )
        )
        or []
    )
    run = get_run_of_chat_session(db_session, chat_session_id, user_id)
    if run is not None:
        sites |= set(run.task.browser_allowed_sites)
    return sites


def allow_browser_site__no_commit(
    db_session: Session, chat_session_id: UUID, user_id: UUID, origin: str
) -> None:
    """Add the site to the automation's list in the chat of its run, else to
    the user's list."""
    run = get_run_of_chat_session(db_session, chat_session_id, user_id)
    if run is not None:
        if origin not in run.task.browser_allowed_sites:
            run.task.browser_allowed_sites = sorted(
                {*run.task.browser_allowed_sites, origin}
            )
        return
    saved = (
        db_session.scalar(
            select(UserPreferences.browser_allowed_sites).where(
                UserPreferences.user_id == user_id
            )
        )
        or []
    )
    if origin not in saved:
        upsert_user_preferences__no_commit(
            db_session, user_id, browser_allowed_sites=sorted({*saved, origin})
        )
