"""The past-chat tools against real Postgres: search, list and read the user's
own chats, and personal context search over memories and chats."""

import json
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import JsonValue
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.agents.tools import ToolInvocation
from onyx.configs.constants import MessageType
from onyx.db.chat import create_new_chat_message, get_chat_sessions_by_user
from onyx.db.chat_search import recent_chat_messages
from onyx.db.enums import IncognitoRecordMode, ScheduledTaskTriggerSource
from onyx.db.memory import MEMORY_INDEX_PATH, write_memory_file
from onyx.db.models import (
    ChatMessage,
    ChatSession,
    ScheduledTask,
    ScheduledTaskRun,
    User,
)
from onyx.db.seeding import environment
from onyx.db.seeding.mock_turn import run_mock_turn
from onyx.db.user_preferences import upsert_user_preferences__no_commit
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.model_response import Delta
from onyx.llm.models import ToolResult
from onyx.tools.constants import READ_MESSAGE_CHARS
from onyx.tools.interface import Tool
from onyx.tools.models import MemoryResult, ToolContext
from onyx.tools.tool_implementations.code_mode.shapes import CODE_MODE_SHAPES
from onyx.tools.tool_implementations.memory.past_chat_tools import (
    PAST_CHAT_TOOLS,
    ConversationSearchTool,
    PersonalContextSearchTool,
    ReadConversationTool,
    RecentChatsTool,
)
from tests.external_dependency_unit.answer.stream_test_utils import final_answer
from tests.external_dependency_unit.code_mode_helpers import (
    ChatLLM,
    code_step,
    last_tool_text,
    send,
    tool_step,
)
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.tools.conftest import create_chat


def _call(
    tool: Tool, arguments: dict[str, JsonValue], *, read_memories: bool = True
) -> ToolResult:
    result = tool.run(
        invocation=ToolInvocation(
            call_id="call",
            arguments=arguments,
            cancellation=CancellationSignal(),
            update=lambda _progress: None,
        ),
        context=ToolContext(inject_memories_in_prompt=read_memories),
    )
    if not isinstance(result, ToolResult):
        raise RuntimeError("a past-chat tool returns a ToolResult")
    return result


def _json(result: ToolResult) -> dict[str, Any]:
    assert not result.is_error, result.content
    return json.loads(result.content)


def _search(
    user_id: UUID,
    query: str,
    current: UUID | None = None,
    zone: str = "UTC",
    **arguments: JsonValue,
) -> list[dict[str, Any]]:
    tool = ConversationSearchTool(user_id, current or uuid4(), 0, zone)
    return _json(_call(tool, {"query": query, **arguments}))["results"]


def _read(
    user_id: UUID,
    conversation_id: str,
    current: UUID | None = None,
    current_response_id: int = 0,
    **arguments: JsonValue,
) -> ToolResult:
    tool = ReadConversationTool(user_id, current or uuid4(), current_response_id, "UTC")
    return _call(tool, {"conversation_id": conversation_id, **arguments})


def _message_ids(db_session: Session, chat_id: UUID) -> list[int]:
    """The user and assistant messages of a chat, oldest first."""
    return list(
        db_session.scalars(
            select(ChatMessage.id)
            .where(ChatMessage.chat_session_id == chat_id)
            .where(
                ChatMessage.message_type.in_([MessageType.USER, MessageType.ASSISTANT])
            )
            .order_by(ChatMessage.id)
        )
    )


def _message_of(page_token: str) -> str:
    """The message id of a read_conversation page_token."""
    return page_token.split(".")[0]


def _turns(count: int) -> list[str | tuple[MessageType, str]]:
    messages: list[str | tuple[MessageType, str]] = []
    for turn in range(1, count + 1):
        messages += [f"Question {turn}", (MessageType.ASSISTANT, f"Answer {turn}")]
    return messages


def test_conversation_search_finds_earlier_messages(
    make_test_user: MakeTestUser, user: User, db_session: Session
) -> None:
    closet = create_chat(
        db_session,
        user.id,
        "I still need to pick up the navy blazer from dry cleaning.",
        (MessageType.ASSISTANT, "Add the pickup to your list so you do not forget."),
        title="Closet cleanup",
    )
    create_chat(db_session, user.id, "My blazer has a stain.", title="Laundry")
    create_chat(
        db_session,
        user.id,
        "The blazer receipt is in my drawer.",
        title="Private",
        incognito=IncognitoRecordMode.USAGE_ONLY,
    )
    deleted = db_session.get(
        ChatSession,
        create_chat(db_session, user.id, "My blazer locker is behind the clock."),
    )
    if deleted is None:
        raise RuntimeError("the chat was just made")
    deleted.deleted = True
    db_session.commit()
    current = create_chat(db_session, user.id, "Which blazer did I leave?", title="Now")
    other = make_test_user("past_chat_search_other")
    create_chat(
        db_session, other.id, "My blazer is at the dry cleaning shop.", title="Theirs"
    )

    results = _search(user.id, "blazer dry cleaning", current)

    # Any word can match; the message that matches more words comes first.
    assert [(hit["title"], hit["role"]) for hit in results] == [
        ("Closet cleanup", "user"),
        ("Laundry", "user"),
    ]
    first = results[0]
    assert first["conversation_id"] == str(closet)
    assert first["url"].endswith(f"/app?chatId={closet}")
    assert first["excerpt"].startswith("I still need to pick up")
    assert first["page_token"] == str(_message_ids(db_session, closet)[0])
    # Incognito, deleted, current and other users' chats never match.
    text = json.dumps(results)
    for hidden in ("receipt", "locker", "Which blazer", "shop"):
        assert hidden not in text
    assert len(_search(user.id, "blazer", current, max_results=1)) == 1
    assert _search(user.id, "kayak") == []


@pytest.mark.parametrize(
    "chats, query, text, found",
    [
        # A negated word does not match everything.
        (
            [
                ("Closet", "Pick up the navy blazer from dry cleaning."),
                ("Garden", "Water the tomatoes on Sunday."),
            ],
            "blazer -receipt",
            "tomatoes",
            False,
        ),
        ([("Trips", "We went CAMPING in Yosemite.")], "camp", "Yosemite", True),
        ([("Kayak plans", "Let us meet at noon.")], "kayak", "noon", False),
    ],
    ids=["negated_word", "stemming_and_case", "titles_alone"],
)
def test_search_query_rules(
    user: User,
    db_session: Session,
    chats: list[tuple[str, str]],
    query: str,
    text: str,
    found: bool,
) -> None:
    for title, message in chats:
        create_chat(db_session, user.id, message, title=title)
    assert (text in json.dumps(_search(user.id, query))) is found


@pytest.mark.parametrize(
    "query",
    [
        'blazer & | ! ( ) : * <-> "',
        '"dry cleaning',
        "'; DROP TABLE chat_message; --",
        "the and of a",
        "🎉",
        "x" * 5_000,
        "OR",
        "-",
    ],
)
def test_odd_queries_never_fail(user: User, db_session: Session, query: str) -> None:
    create_chat(db_session, user.id, "Pick up the navy blazer from dry cleaning.")
    assert len(_search(user.id, query)) <= 1


def test_long_message_is_excerpted(user: User, db_session: Session) -> None:
    long = (
        ("filler words here. " * 200)
        + "The secret word is pineapple. "
        + ("more filler. " * 200)
    )
    create_chat(db_session, user.id, long)
    [hit] = _search(user.id, "pineapple")
    assert "pineapple" in hit["excerpt"]
    assert len(hit["excerpt"]) < 800


def test_search_returns_messages_and_excerpts_verbatim(
    user: User, db_session: Session
) -> None:
    short = (
        "## Sparrow notes\n> **Sparrow** is 2**10 good, `__init__` runs, "
        "a * b holds, see [Sparrow](https://example.com/sparrow)"
    )
    create_chat(db_session, user.id, short)
    # A bold span longer than an excerpt: the excerpt keeps the text as it is,
    # its opening `**` included.
    long = (
        ("Some filler about other books. " * 30)
        + "**Sparrow "
        + ("is a long bold passage about first contact. " * 30)
        + "**"
    )
    create_chat(db_session, user.id, long)

    excerpts = [hit["excerpt"] for hit in _search(user.id, "Sparrow")]

    assert short in excerpts
    [cut] = [excerpt for excerpt in excerpts if excerpt != short]
    assert "**Sparrow is a long bold passage" in cut


def test_search_finds_scheduled_task_runs_but_dreams_do_not(
    user: User, db_session: Session
) -> None:
    """A scheduled task's runs are the user's chats, so search finds them. A
    dream skips them: a run's user message is the task's prompt."""
    run_chat = create_chat(
        db_session,
        user.id,
        "Summarize the oboe reed suppliers.",
        (MessageType.ASSISTANT, "The best oboe reed supplier this week is Reedy Co."),
        title="Weekly reeds",
    )
    _scheduled_run(db_session, user.id, run_chat)

    assert "Reedy Co" in json.dumps(_search(user.id, "oboe reed supplier"))
    since = datetime.now(timezone.utc) - timedelta(days=1)
    dreamed = recent_chat_messages(
        user.id,
        since,
        until=datetime.now(timezone.utc),
        limit=50,
        max_chars=500,
        db_session=db_session,
    )
    assert all(m.chat_session_id != run_chat for m in dreamed)


def test_within_conversation_id_searches_one_chat_even_the_current_one(
    make_test_user: MakeTestUser, user: User, db_session: Session
) -> None:
    current = create_chat(db_session, user.id, "The kayak is blue.", title="Now")
    earlier = create_chat(db_session, user.id, "The kayak is red.", title="Earlier")
    theirs = create_chat(
        db_session, make_test_user("past_chat_within_other").id, "My kayak is green."
    )

    assert [hit["excerpt"] for hit in _search(user.id, "kayak", current)] == [
        "The kayak is red."
    ]
    for chat, excerpts in (
        (current, ["The kayak is blue."]),
        (earlier, ["The kayak is red."]),
        (theirs, []),
    ):
        hits = _search(user.id, "kayak", current, within_conversation_id=str(chat))
        assert [hit["excerpt"] for hit in hits] == excerpts


@pytest.mark.parametrize(
    "incognito", [None, IncognitoRecordMode.FULL_HISTORY], ids=["normal", "incognito"]
)
def test_within_the_current_chat_searches_it_when_it_keeps_its_text(
    user: User, db_session: Session, incognito: IncognitoRecordMode | None
) -> None:
    current = create_chat(
        db_session, user.id, "The kayak is blue.", incognito=incognito
    )
    other = create_chat(
        db_session,
        user.id,
        "The kayak is green.",
        incognito=IncognitoRecordMode.USAGE_ONLY,
    )

    within = _search(user.id, "kayak", current, within_conversation_id=str(current))
    assert [hit["excerpt"] for hit in within] == ["The kayak is blue."]
    # Another incognito chat stays hidden.
    assert _search(user.id, "kayak", current, within_conversation_id=str(other)) == []


def test_read_conversation_opens_at_a_hit_with_its_question(
    user: User, db_session: Session
) -> None:
    chat = create_chat(db_session, user.id, *_turns(4), title="Four turns")
    ids = _message_ids(db_session, chat)
    [hit] = [
        hit for hit in _search(user.id, '"Answer 3"') if hit["excerpt"] == "Answer 3"
    ]

    page = _json(_read(user.id, str(chat), page_token=hit["page_token"], max_turns=1))

    assert page["title"] == "Four turns"
    assert [(m["role"], m["text"]) for m in page["messages"]] == [
        ("user", "Question 3"),
        ("assistant", "Answer 3"),
    ]
    assert _message_of(page["messages"][1]["page_token"]) == hit["page_token"]
    assert _message_of(page["prev_page_token"]) == str(ids[2])
    assert _message_of(page["next_page_token"]) == str(ids[6])
    after = _json(
        _read(user.id, str(chat), page_token=page["next_page_token"], max_turns=5)
    )
    assert [m["text"] for m in after["messages"]] == ["Question 4", "Answer 4"]
    assert after["next_page_token"] is None
    assert _message_of(after["prev_page_token"]) == str(ids[0])
    start = _json(_read(user.id, str(chat), max_turns=2))
    assert [m["text"] for m in start["messages"]] == [
        "Question 1",
        "Answer 1",
        "Question 2",
        "Answer 2",
    ]
    assert start["prev_page_token"] is None
    assert _message_of(start["next_page_token"]) == str(ids[4])


def test_read_conversation_follows_the_branch_of_its_page_token(
    user: User, db_session: Session
) -> None:
    chat = create_chat(
        db_session,
        user.id,
        "Name a fruit.",
        (MessageType.ASSISTANT, "Apple."),
    )
    question = db_session.get(ChatMessage, _message_ids(db_session, chat)[0])
    if question is None:
        raise RuntimeError("the chat was just made")
    first_answer = question.latest_child_message_id
    # A regenerated answer becomes the latest branch.
    create_new_chat_message(
        chat, question, "Banana.", 0, MessageType.ASSISTANT, db_session
    )

    latest = _json(_read(user.id, str(chat)))
    assert [m["text"] for m in latest["messages"]] == ["Name a fruit.", "Banana."]
    earlier = _json(_read(user.id, str(chat), page_token=str(first_answer)))
    assert [m["text"] for m in earlier["messages"]] == ["Name a fruit.", "Apple."]


def test_the_previous_page_ends_before_this_page(
    user: User, db_session: Session
) -> None:
    chat = create_chat(db_session, user.id, *_turns(2))
    ids = _message_ids(db_session, chat)

    page = _json(_read(user.id, str(chat), page_token=str(ids[2])))
    assert [m["text"] for m in page["messages"]] == ["Question 2", "Answer 2"]
    previous = _json(_read(user.id, str(chat), page_token=page["prev_page_token"]))

    assert [m["text"] for m in previous["messages"]] == ["Question 1", "Answer 1"]
    assert _message_of(previous["next_page_token"]) == str(ids[2])
    too_long = _read(user.id, str(chat), page_token="9" * 40)
    assert too_long.is_error
    assert "is not a page_token" in too_long.content


def test_page_tokens_stay_on_the_branch_of_the_page(
    user: User, db_session: Session
) -> None:
    chat = create_chat(
        db_session,
        user.id,
        "Name a color.",
        (MessageType.ASSISTANT, "Red."),
        "Name a fruit.",
        (MessageType.ASSISTANT, "Apple."),
    )
    ids = _message_ids(db_session, chat)
    question = db_session.get(ChatMessage, ids[2])
    if question is None:
        raise RuntimeError("the chat was just made")
    # A regenerated answer becomes the latest branch.
    create_new_chat_message(
        chat, question, "Banana.", 0, MessageType.ASSISTANT, db_session
    )

    old = _json(_read(user.id, str(chat), page_token=str(ids[3]), max_turns=1))
    assert [m["text"] for m in old["messages"]] == ["Name a fruit.", "Apple."]
    before = _json(
        _read(user.id, str(chat), page_token=old["prev_page_token"], max_turns=1)
    )
    assert [m["text"] for m in before["messages"]] == ["Name a color.", "Red."]
    back = _json(
        _read(user.id, str(chat), page_token=before["next_page_token"], max_turns=1)
    )
    assert [m["text"] for m in back["messages"]] == ["Name a fruit.", "Apple."]


def test_current_rereads_earlier_turns_of_this_chat(
    user: User, db_session: Session
) -> None:
    chat = create_chat(
        db_session,
        user.id,
        *_turns(3),
        "Question 4",
        (MessageType.ASSISTANT, "The answer this turn is writing"),
        title="Now",
    )
    ids = _message_ids(db_session, chat)
    # A compaction summary sits in the tree but is not a turn.
    db_session.add(
        ChatMessage(
            chat_session_id=chat,
            parent_message_id=ids[3],
            message="Summary of turns 1 and 2",
            token_count=0,
            message_type=MessageType.SUMMARY,
        )
    )
    db_session.commit()

    page = _json(_read(user.id, "current", chat, current_response_id=ids[-1]))

    assert page["conversation_id"] == str(chat)
    assert [m["text"] for m in page["messages"]] == [
        "Question 1",
        "Answer 1",
        "Question 2",
        "Answer 2",
        "Question 3",
        "Answer 3",
        "Question 4",
    ]


def test_read_conversation_reads_only_the_users_own_visible_chats(
    make_test_user: MakeTestUser, user: User, db_session: Session
) -> None:
    own = create_chat(db_session, user.id, "Mine.")
    theirs = create_chat(
        db_session, make_test_user("past_chat_read_other").id, "Theirs."
    )
    incognito = create_chat(
        db_session, user.id, "Hidden.", incognito=IncognitoRecordMode.USAGE_ONLY
    )
    deleted = create_chat(db_session, user.id, "Gone.")
    deleted_row = db_session.get(ChatSession, deleted)
    if deleted_row is None:
        raise RuntimeError("the chat was just made")
    deleted_row.deleted = True
    db_session.commit()

    for chat in (theirs, incognito, deleted, uuid4()):
        result = _read(user.id, str(chat))
        assert result.is_error
        assert "no chat with this conversation_id" in result.content
    foreign_token = str(_message_ids(db_session, theirs)[0])
    result = _read(user.id, str(own), page_token=foreign_token)
    assert result.is_error and "not a message of that chat" in result.content
    assert "Theirs." not in result.content
    assert _read(user.id, "not-a-uuid").is_error
    assert _read(user.id, str(own), page_token="abc").is_error


def test_long_messages_are_cut_and_a_page_ends_at_its_limit(
    user: User, db_session: Session
) -> None:
    long = "x" * (READ_MESSAGE_CHARS + 500)
    chat = create_chat(
        db_session,
        user.id,
        *[
            message
            for _ in range(20)
            for message in (long, (MessageType.ASSISTANT, "ok"))
        ],
    )
    ids = _message_ids(db_session, chat)

    page = _json(_read(user.id, str(chat), max_turns=50))

    first = page["messages"][0]["text"]
    assert first.startswith("x" * READ_MESSAGE_CHARS)
    assert first.endswith("[500 more characters]")
    # The eighth turn passes the page's characters, so the page ends there.
    assert len(page["messages"]) == 16
    assert _message_of(page["next_page_token"]) == str(ids[16])
    # The previous page ends right before this page's first turn, though fewer
    # than `max_turns` turns fit in its characters.
    later = _json(_read(user.id, str(chat), page_token=str(ids[24]), max_turns=10))
    previous = _json(
        _read(user.id, str(chat), page_token=later["prev_page_token"], max_turns=10)
    )
    assert len(previous["messages"]) == 16
    assert _message_of(previous["messages"][-1]["page_token"]) == str(ids[23])
    assert _message_of(previous["next_page_token"]) == str(ids[24])


def test_recent_chats_lists_newest_first_within_a_range(
    monkeypatch: pytest.MonkeyPatch,
    make_test_user: MakeTestUser,
    user: User,
    db_session: Session,
) -> None:
    now = datetime.now(timezone.utc)
    chats = {
        title: create_chat(db_session, user.id, f"About {title}.", title=title)
        for title in ("Oldest", "Older", "Newer", "Current")
    }
    monkeypatch.setattr(environment, "LOCAL_SEEDING", True)
    local, _ = run_mock_turn(
        db_session, user, title="Local report", prompt="Check", answer="Done"
    )
    assert local in {
        chat.id for chat in get_chat_sessions_by_user(user.id, False, db_session)
    }
    hidden = [
        local,
        create_chat(
            db_session,
            user.id,
            "Hidden.",
            title="Private",
            incognito=IncognitoRecordMode.USAGE_ONLY,
        ),
        create_chat(db_session, make_test_user("past_chat_recent_other").id, "Theirs."),
    ]
    for days, title in ((3, "Oldest"), (2, "Older"), (1, "Newer"), (0, "Current")):
        row = db_session.get(ChatSession, chats[title])
        if row is None:
            raise RuntimeError("the chat was just made")
        row.time_updated = now - timedelta(days=days)
    db_session.commit()
    tool = RecentChatsTool(user.id, chats["Current"], 0, "UTC")

    def titles(**arguments: JsonValue) -> list[str]:
        result = _call(tool, arguments)
        assert result.details == MemoryResult(
            command="recent_chats", path=None, changed=False
        )
        return [chat["title"] for chat in _json(result)["chats"]]

    assert titles() == ["Newer", "Older", "Oldest"]
    assert titles(n=1) == ["Newer"]
    assert titles(after=(now - timedelta(days=2, hours=12)).isoformat()) == [
        "Newer",
        "Older",
    ]
    assert titles(before=(now - timedelta(days=1, hours=12)).isoformat()) == [
        "Older",
        "Oldest",
    ]
    # A date without a time or zone is midnight in the user's zone, here UTC.
    assert titles(before=(now - timedelta(days=2)).date().isoformat()) == ["Oldest"]
    listed = json.dumps(_json(_call(tool, {"n": 20})))
    assert all(str(chat) not in listed for chat in hidden)
    assert _call(tool, {"n": 21}).is_error


def _set_time(db_session: Session, chat_id: UUID, at: datetime) -> None:
    """Move a chat's update time and its messages' sent times to `at`."""
    row = db_session.get(ChatSession, chat_id)
    if row is None:
        raise RuntimeError("the chat was just made")
    row.time_updated = at
    for message in db_session.scalars(
        select(ChatMessage).where(ChatMessage.chat_session_id == chat_id)
    ):
        message.time_sent = at
    db_session.commit()


def _scheduled_run(db_session: Session, user_id: UUID, chat_id: UUID) -> None:
    task = ScheduledTask(
        user_id=user_id,
        name="Weekly reeds",
        prompt="Summarize the oboe reed suppliers.",
        rrule="FREQ=WEEKLY",
        editor_mode="simple",
    )
    db_session.add(task)
    db_session.flush()
    db_session.add(
        ScheduledTaskRun(
            task_id=task.id,
            chat_session_id=chat_id,
            trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
        )
    )
    db_session.commit()


def test_times_without_a_zone_and_shown_times_are_in_the_users_zone(
    user: User, db_session: Session
) -> None:
    # 05:00 on Jan 11 in Tokyo, and 21:00 on Jan 10.
    late = create_chat(db_session, user.id, "The kayak is red.", title="Late")
    early = create_chat(db_session, user.id, "The canoe is blue.", title="Early")
    _set_time(db_session, late, datetime(2026, 1, 10, 20, tzinfo=timezone.utc))
    _set_time(db_session, early, datetime(2026, 1, 10, 12, tzinfo=timezone.utc))
    tokyo = RecentChatsTool(user.id, uuid4(), 0, "Asia/Tokyo")

    listed = _json(_call(tokyo, {"before": "2026-01-11"}))["chats"]

    # Midnight in Tokyo is 15:00 UTC on Jan 10.
    assert [chat["title"] for chat in listed] == ["Early"]
    assert listed[0]["updated_at"] == "2026-01-10T21:00:00+09:00"
    [hit] = _search(user.id, "kayak", zone="Asia/Tokyo")
    assert hit["date"] == "2026-01-11"
    context = PersonalContextSearchTool(user.id, uuid4(), 0, "Asia/Tokyo")
    [message] = _json(_call(context, {"query": "kayak"}))["messages"]
    assert message["content"].startswith('2026-01-11 · "Late"')


def test_recent_chats_lists_scheduled_task_runs_as_search_and_read_do(
    user: User, db_session: Session
) -> None:
    run_chat = create_chat(
        db_session, user.id, "Summarize the oboe reed suppliers.", title="Reeds"
    )
    _scheduled_run(db_session, user.id, run_chat)

    listed = _json(_call(RecentChatsTool(user.id, uuid4(), 0, "UTC"), {}))
    assert [chat["conversation_id"] for chat in listed["chats"]] == [str(run_chat)]
    assert _search(user.id, "oboe")
    assert not _read(user.id, str(run_chat)).is_error


@pytest.mark.parametrize(
    "incognito", [None, IncognitoRecordMode.FULL_HISTORY], ids=["normal", "incognito"]
)
def test_the_current_chat_reads_the_same_by_its_id_or_current(
    user: User, db_session: Session, incognito: IncognitoRecordMode | None
) -> None:
    chat = create_chat(
        db_session,
        user.id,
        "Question 1",
        (MessageType.ASSISTANT, "Answer 1"),
        "Question 2",
        (MessageType.ASSISTANT, "The answer this turn is writing"),
        incognito=incognito,
    )
    response = _message_ids(db_session, chat)[-1]

    by_name = _json(_read(user.id, "current", chat, current_response_id=response))
    by_id = _json(_read(user.id, str(chat), chat, current_response_id=response))

    assert by_id == by_name
    assert [m["text"] for m in by_id["messages"]] == [
        "Question 1",
        "Answer 1",
        "Question 2",
    ]
    if incognito is not None:
        # From another chat, an incognito chat stays hidden.
        assert _read(user.id, str(chat)).is_error


def test_a_content_free_current_chat_says_it_keeps_no_text(
    user: User, db_session: Session
) -> None:
    # A content-free incognito chat saves its messages without their text.
    chat = create_chat(
        db_session,
        user.id,
        "",
        (MessageType.ASSISTANT, ""),
        "",
        incognito=IncognitoRecordMode.USAGE_ONLY,
    )
    response = _message_ids(db_session, chat)[-1]

    result = _read(user.id, "current", chat, current_response_id=response)

    assert result.is_error
    assert "keeps no text" in result.content
    assert _search(user.id, "kayak", chat, within_conversation_id=str(chat)) == []


def test_recent_sessions_read_a_bounded_page_and_skip_failed_chats(
    user: User, db_session: Session, executed_sql: list[str]
) -> None:
    now = datetime.now(timezone.utc)
    kept = create_chat(db_session, user.id, "Kept.", title="Kept")
    _set_time(db_session, kept, now - timedelta(hours=2))
    # Newer chats that failed: only their system message.
    for _ in range(3):
        failed = create_chat(db_session, user.id, title="Failed")
        row = db_session.get(ChatSession, failed)
        if row is None:
            raise RuntimeError("the chat was just made")
        row.time_created = now - timedelta(hours=1)
        row.time_updated = now - timedelta(hours=1)
    db_session.commit()
    executed_sql.clear()

    sessions = get_chat_sessions_by_user(user.id, False, db_session, limit=2)

    assert [session.id for session in sessions] == [kept]
    session_reads = [
        sql for sql in executed_sql if sql.lstrip().startswith("SELECT chat_session.")
    ]
    assert session_reads and all("LIMIT" in sql for sql in session_reads)


@pytest.mark.parametrize("read_memories", [True, False])
def test_personal_context_search_merges_memories_and_chats(
    user: User, db_session: Session, read_memories: bool
) -> None:
    write_memory_file(
        user.id, MEMORY_INDEX_PATH, "- Keeps bees\n- Blazer size 40", None, db_session
    )
    write_memory_file(user.id, "closet.md", "- Navy blazer: wool", None, db_session)
    errands = create_chat(
        db_session,
        user.id,
        "I left the blazer at the dry cleaner.",
        (MessageType.ASSISTANT, "Pick up the blazer on Friday."),
        title="Errands",
    )
    _set_time(db_session, errands, datetime(2026, 3, 4, 12, tzinfo=timezone.utc))
    tool = PersonalContextSearchTool(user.id, uuid4(), 0, "UTC")

    result = _call(tool, {"query": "blazer"}, read_memories=read_memories)

    found = _json(result)
    assert found["error"] is None
    memories = [m for m in found["messages"] if m["author_role"] == "memory"]
    chats = [m for m in found["messages"] if m["author_role"] != "memory"]
    assert memories == (
        [
            {"author_role": "memory", "content": "MEMORY.md: - Blazer size 40"},
            {"author_role": "memory", "content": "closet.md: - Navy blazer: wool"},
        ]
        if read_memories
        else []
    )
    assert sorted((m["author_role"], m["content"]) for m in chats) == [
        ("assistant", '2026-03-04 · "Errands": Pick up the blazer on Friday.'),
        ("user", '2026-03-04 · "Errands": I left the blazer at the dry cleaner.'),
    ]
    assert result.details == MemoryResult(
        command="search_personal_context", path=None, query="blazer", changed=False
    )
    blank = _call(tool, {"query": " "})
    failed = json.loads(blank.content)
    assert blank.is_error
    assert blank.structured_content == failed
    assert failed["messages"] == [] and failed["error"]


@pytest.mark.parametrize("family", list(ToolFamily))
@pytest.mark.parametrize("search_past_chats", [True, False])
def test_the_search_past_chats_preference_offers_the_past_chat_tools(
    user: User, db_session: Session, family: ToolFamily, search_past_chats: bool
) -> None:
    upsert_user_preferences__no_commit(
        db_session, user.id, search_past_chats=search_past_chats
    )
    db_session.commit()
    llm = ChatLLM([Delta(content="Done.")], family=family)

    parts = send(create_chat(db_session, user.id), user, llm, "Hi.", code_mode=False)

    assert final_answer(parts) == "Done."
    offered = {tool["function"]["name"] for tool in llm.requests[0]["tools"]}
    every = {tool.NAME for tools in PAST_CHAT_TOOLS.values() for tool in tools}
    expected = {tool.NAME for tool in PAST_CHAT_TOOLS[family]}
    assert offered & every == (expected if search_past_chats else set())


def test_current_rereads_the_earlier_turns_of_a_running_chat(
    user: User, db_session: Session
) -> None:
    chat = create_chat(db_session, user.id)
    first = ChatLLM(
        [Delta(content="Sure, the pass code is 4417.")], family=ToolFamily.CLAUDE
    )
    send(chat, user, first, "Remember the pass code.", code_mode=False)
    llm = ChatLLM(
        [
            tool_step("read_conversation", "read", {"conversation_id": "current"}),
            Delta(content="Done."),
        ],
        family=ToolFamily.CLAUDE,
    )

    parts = send(chat, user, llm, "What was the pass code?", code_mode=False)

    assert final_answer(parts) == "Done."
    page = json.loads(last_tool_text(llm, "read"))
    assert [m["text"] for m in page["messages"]] == [
        "Remember the pass code.",
        "Sure, the pass code is 4417.",
        "What was the pass code?",
    ]


def test_a_program_gets_personal_context_as_a_call_tool_result(
    user: User, db_session: Session
) -> None:
    create_chat(db_session, user.id, "My blazer is at the dry cleaner.")
    shape = CODE_MODE_SHAPES[ToolFamily.OPENAI]
    llm = ChatLLM(
        [
            code_step(
                shape,
                "run",
                'result = await tools.personal_context_search(query="blazer")\n'
                'print(result["structuredContent"]["messages"][0]["author_role"])\n'
                'print(result["content"][0]["type"])',
            ),
            Delta(content="Done."),
        ]
    )

    parts = send(create_chat(db_session, user.id), user, llm, "Where is my blazer?")

    assert final_answer(parts) == "Done."
    output = last_tool_text(llm, "run")
    assert "user\ntext" in output, output
