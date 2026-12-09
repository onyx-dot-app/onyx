from uuid import uuid4

from sqlalchemy.orm import Session

from onyx.auth.users import get_anonymous_user
from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.chat import get_chat_session_by_id
from onyx.onyxbot.slack.handlers.handle_regular_answer import _resolve_chat_session
from onyx.onyxbot.slack.models import SlackMessageInfo, ThreadMessage
from onyx.onyxbot.slack.thread_turn import (
    bot_is_in_thread,
    bot_thread_session_ids,
    remember_bot_thread,
    remember_seen_message,
    seen_message_ts,
)
from tests.external_dependency_unit.conftest import create_test_user


def _message_info(thread_ts: str, is_slash_command: bool = False) -> SlackMessageInfo:
    return SlackMessageInfo(
        thread_messages=[ThreadMessage(message="question")],
        channel_to_respond="C123",
        msg_to_respond=None if is_slash_command else thread_ts,
        thread_to_respond=None if is_slash_command else thread_ts,
        sender_id="U123",
        email=None,
        bypass_filters=True,
        is_slash_command=is_slash_command,
        is_bot_dm=False,
    )


def _thread_ts() -> str:
    return f"{uuid4().int % 10**10}.{uuid4().int % 10**6:06d}"


def test_thread_reuses_its_session(db_session: Session) -> None:
    user = create_test_user(db_session, "slack_thread")
    thread_ts = _thread_ts()

    first_id, first_is_new = _resolve_chat_session(
        message_info=_message_info(thread_ts),
        persona_id=DEFAULT_PERSONA_ID,
        search_user=user,
    )
    second_id, second_is_new = _resolve_chat_session(
        message_info=_message_info(thread_ts),
        persona_id=DEFAULT_PERSONA_ID,
        search_user=user,
    )

    assert first_is_new
    assert not second_is_new
    assert second_id == first_id
    session = get_chat_session_by_id(
        chat_session_id=first_id, user_id=user.id, db_session=db_session
    )
    assert session.slack_thread_id == thread_ts
    assert session.onyxbot_flow


def test_thread_session_is_not_shared_across_identities(db_session: Session) -> None:
    first_user = create_test_user(db_session, "slack_thread_a")
    second_user = create_test_user(db_session, "slack_thread_b")
    thread_ts = _thread_ts()

    session_ids = {
        _resolve_chat_session(
            message_info=_message_info(thread_ts),
            persona_id=DEFAULT_PERSONA_ID,
            search_user=search_user,
        )[0]
        for search_user in (first_user, second_user, get_anonymous_user())
    }

    assert len(session_ids) == 3


def test_slash_command_gets_a_new_session(db_session: Session) -> None:
    user = create_test_user(db_session, "slack_slash")

    first_id, first_is_new = _resolve_chat_session(
        message_info=_message_info(_thread_ts(), is_slash_command=True),
        persona_id=DEFAULT_PERSONA_ID,
        search_user=user,
    )
    second_id, second_is_new = _resolve_chat_session(
        message_info=_message_info(_thread_ts(), is_slash_command=True),
        persona_id=DEFAULT_PERSONA_ID,
        search_user=user,
    )

    assert first_is_new and second_is_new
    assert first_id != second_id
    session = get_chat_session_by_id(
        chat_session_id=first_id, user_id=user.id, db_session=db_session
    )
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
