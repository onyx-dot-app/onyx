from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from onyx.auth.users import get_anonymous_user
from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.chat import get_chat_session_by_id
from onyx.db.models import User
from onyx.onyxbot.slack.handlers.handle_agent_answer import _resolve_chat_session
from onyx.onyxbot.slack.thread_turn import (
    bot_is_in_thread,
    bot_thread_session_ids,
    remember_bot_thread,
    remember_seen_message,
    seen_message_ts,
)
from tests.external_dependency_unit.conftest import create_test_user
from tests.unit.onyx.onyxbot.slack_turn_fakes import message_info


def _thread_ts() -> str:
    return f"{uuid4().int % 10**10}.{uuid4().int % 10**6:06d}"


def _resolve(thread_ts: str | None, user: User) -> tuple[UUID, bool]:
    info = message_info(thread_to_respond=thread_ts, is_slash_command=thread_ts is None)
    return _resolve_chat_session(info, DEFAULT_PERSONA_ID, user)


def test_a_thread_keeps_one_session_for_each_identity(db_session: Session) -> None:
    user = create_test_user(db_session, "slack_thread_a")
    other = create_test_user(db_session, "slack_thread_b")
    thread_ts = _thread_ts()

    session_id, is_new = _resolve(thread_ts, user)

    assert is_new
    assert _resolve(thread_ts, user) == (session_id, False)
    others = {_resolve(thread_ts, u)[0] for u in (other, get_anonymous_user())}
    assert len({session_id, *others}) == 3
    session = get_chat_session_by_id(session_id, user.id, db_session)
    assert session.slack_thread_id == thread_ts
    assert session.onyxbot_flow


def test_slash_command_gets_a_new_session(db_session: Session) -> None:
    user = create_test_user(db_session, "slack_slash")

    session_id, is_new = _resolve(None, user)

    assert is_new
    assert _resolve(None, user)[0] != session_id
    session = get_chat_session_by_id(session_id, user.id, db_session)
    assert session.slack_thread_id is None
    assert session.onyxbot_flow


def test_only_the_bot_that_answered_is_in_the_thread() -> None:
    thread_ts = _thread_ts()
    session_id = uuid4()
    assert not bot_is_in_thread(1, "C123", thread_ts)

    remember_bot_thread(1, "C123", thread_ts, session_id)

    assert bot_is_in_thread(1, "C123", thread_ts)
    assert not bot_is_in_thread(2, "C123", thread_ts)
    assert not bot_is_in_thread(1, "C999", thread_ts)
    assert bot_thread_session_ids(1, "C123", thread_ts) == [session_id]


def test_a_session_remembers_the_last_message_it_took_in() -> None:
    session_id = uuid4()
    assert seen_message_ts(session_id) is None

    remember_seen_message(session_id, "1700000000.000100")

    assert seen_message_ts(session_id) == "1700000000.000100"
