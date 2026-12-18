"""The local chat gallery and the fixed-size history used by reporting tests."""

import os
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from itertools import cycle, islice, product
from pathlib import Path
from random import randint
from typing import Literal
from uuid import UUID, uuid5

from pydantic import JsonValue, TypeAdapter
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.orm import Session, selectinload

from onyx.configs.app_configs import (
    DEV_MODE,
    POSTGRES_DB,
    POSTGRES_HOST,
    POSTGRES_PORT,
    POSTGRES_USER,
)
from onyx.configs.constants import DEFAULT_PERSONA_ID, MessageType
from onyx.db.chat import create_chat_session__no_commit, create_new_chat_message
from onyx.db.engine.sql_engine import (
    SYNC_DB_API,
    build_connection_string,
    get_session_with_current_tenant,
)
from onyx.db.enums import ChatSessionSharedStatus
from onyx.db.models import ChatInput, ChatMessage, ChatSession, User
from onyx.db.seeding.models import Example, SeedState, Turn
from shared_configs.configs import MULTI_TENANT


def _matches_local_destination() -> bool:
    # SQLAlchemy query parameters can override the host and port checked by ODS.
    try:
        url = make_url(
            build_connection_string(
                db_api=SYNC_DB_API,
                user=POSTGRES_USER,
                host=POSTGRES_HOST,
                port=POSTGRES_PORT,
                db=POSTGRES_DB,
            )
        )
        return (
            not url.query
            and url.host == POSTGRES_HOST
            and url.port == int(POSTGRES_PORT)
            and url.database == POSTGRES_DB
            and url.username == POSTGRES_USER
        )
    except (ArgumentError, ValueError):
        return False


LOCAL_SEEDING = (
    DEV_MODE
    and not MULTI_TENANT
    and POSTGRES_HOST in {"localhost", "127.0.0.1", "::1"}
    # libpq can connect to a different address even with a loopback host.
    and not os.environ.get("PGHOSTADDR")
    and not os.environ.get("PGSERVICE")
    and _matches_local_destination()
)


@lru_cache(maxsize=1)
def chat_examples() -> list[Example]:
    examples = TypeAdapter(list[Example]).validate_json(
        Path(__file__).with_name("chat_examples.json").read_bytes()
    )
    # Exercise every approval and question resolution without duplicating the requests.
    by_name = {c.name: c for c in examples}
    for outcome in (
        "approved_for_chat",
        "approved_for_command",
        "disabled",
        "cancelled",
        "auto",
    ):
        request = by_name["Approval requested"]
        resolution = {
            "type": "tool_approval_resolved",
            "approval_id": "dev-review",
            "outcome": "approved" if outcome == "auto" else outcome,
            "auto_approved": outcome == "auto",
        }
        examples.append(
            Example(
                name=f"Approval · {outcome.replace('_', ' ')}",
                question=request.question,
                answer=f"Action status: {outcome.replace('_', ' ')}.",
                steps=[[*request.steps[0], resolution, {"type": "section_end"}]],
            )
        )
    for outcome in ("card", "message", "declined", "cancelled"):
        request = by_name["Clarifying question"]
        result: dict[str, JsonValue] = {
            "type": "tool_question_resolved",
            "question_request_id": "dev-study",
            "outcome": outcome,
        }
        if outcome in ("card", "message"):
            result.update(outcome="answered", answered_via=outcome)
            if outcome == "card":
                result["answers"] = [
                    {"question_id": "audience", "option_labels": ["New users"]}
                ]
            else:
                result["message"] = "Focus on new users."
        examples.append(
            Example(
                name=f"Question · {outcome}",
                question=request.question,
                answer="Start with five new users."
                if outcome in ("card", "message")
                else "The study is on hold.",
                steps=[[*request.steps[0], result, {"type": "section_end"}]],
            )
        )
    for compare in (True, False):
        # Keep a successful sibling for every incomplete generation.
        turns = [
            Turn(
                question=f"Summarize milestone {index}.",
                answer="The team finished" if partial else "",
                alternative=f"Milestone {index} passed review.",
                compare=compare,
                error="Provider timed out." if failed else None,
                stop=None if failed else "user_cancelled",
            )
            for index, (partial, failed) in enumerate(
                product((False, True), repeat=2), 1
            )
        ]
        examples.append(
            Example(
                name="Partial model comparisons" if compare else "Recovered retries",
                question="How many milestones are in the release?",
                answer="Four milestones.",
                followups=turns,
            )
        )
    return examples


def answer_time(created: datetime, index: int) -> datetime:
    return created + timedelta(seconds=2 * (index + 1))


def _write_chat(
    db: Session,
    chat: ChatSession,
    example: Example,
    when: datetime,
    limit: int | None = None,
) -> None:
    parent = ChatMessage(
        chat_session_id=chat.id,
        parent_message_id=None,
        message="",
        token_count=0,
        message_type=MessageType.SYSTEM,
        time_sent=when,
    )
    db.add(parent)
    db.flush()
    chat.time_created = when
    turns = example.turns()
    if limit is not None:
        turns = list(islice(cycle(turns), (limit + 1) // 2))
    for index, turn in enumerate(turns):
        question = create_new_chat_message(
            chat.id,
            parent,
            turn.question,
            0,
            MessageType.USER,
            db,
            commit=False,
            update_recency=False,
            files=turn.files if limit is None else None,
        )
        question.time_sent = when + timedelta(seconds=2 * index + 1)
        if limit == index * 2 + 1:
            parent = question
            break
        answers = [turn.answer]
        if limit is None and turn.alternative is not None:
            answers.append(turn.alternative)
        for variant, text in enumerate(answers):
            parent = create_new_chat_message(
                chat.id,
                question,
                text,
                0,
                MessageType.ASSISTANT,
                db,
                commit=False,
                error=turn.error if limit is None and not variant else None,
            )
            parent.time_sent = answer_time(when, index)
            parent.model_display_name = (
                "pytest-model"
                if limit is not None
                else ("Model B" if variant else "Model A")
            )
            parent.is_multi_model_response = limit is None and turn.compare
    chat.time_updated = parent.time_sent


def seed_chat_history(
    num_sessions: int,
    num_messages: int,
    days: int,
    user_id: UUID | None = None,
    persona_id: int | None = None,
) -> None:
    """Generate an exact volume of messages for usage reports, in new sessions only."""
    if min(num_sessions, num_messages, days) < 0:
        raise ValueError("Counts and days must be nonnegative")
    now = datetime.now(timezone.utc) - timedelta(seconds=num_messages)
    with get_session_with_current_tenant() as db:
        for i, example in enumerate(islice(cycle(chat_examples()), num_sessions)):
            chat = create_chat_session__no_commit(
                db, f"{example.name} · {i + 1}", user_id, persona_id
            )
            # Usage exports page strictly after the last creation timestamp.
            created = now - timedelta(days=randint(0, days), microseconds=i)
            _write_chat(db, chat, example, created, num_messages)
        db.commit()


def examples_by_id(user_id: UUID) -> dict[UUID, Example]:
    return {
        uuid5(user_id, "onyx/dev/chats/" + example.name): example
        for example in chat_examples()
    }


def _unchanged(chat: ChatSession, example: Example, *, include_renamed: bool) -> bool:
    expected = [""]
    for turn in example.turns():
        expected.extend([turn.question, turn.answer])
        if turn.alternative is not None:
            expected.append(turn.alternative)
    messages = sorted(chat.messages, key=lambda m: m.id)
    # The seeder selects the last inserted child at each fork, with no preference.
    latest = {message.parent_message_id: message.id for message in messages}
    return (
        (chat.description == example.name or include_renamed)
        and chat.persona_id == DEFAULT_PERSONA_ID
        and chat.project_id is None
        # False selects the sandbox browser. Only None inherits the user default.
        and chat.use_chrome is None
        and chat.current_alternate_model is None
        and chat.llm_override is None
        and chat.temperature_override is None
        and chat.reasoning_effort_override is None
        and chat.prompt_override is None
        and chat.tool_options is None
        and chat.tool_argument_headers is None
        and chat.queue_paused_at is None
        and chat.shared_status == ChatSessionSharedStatus.PRIVATE
        and [m.message for m in messages] == expected
        and all(
            not m.chat_message_feedbacks
            and m.preferred_response_id is None
            and m.latest_child_message_id == latest.get(m.id)
            for m in messages
        )
    )


def _load_gallery(
    db: Session, user_id: UUID, *, for_update: bool, include_renamed: bool = False
) -> tuple[dict[UUID, Example], dict[UUID, ChatSession], set[UUID]]:
    if not LOCAL_SEEDING:
        raise ValueError("Demo chats require a local development database")
    examples = examples_by_id(user_id)
    query = select(ChatSession).where(
        ChatSession.user_id == user_id, ChatSession.id.in_(examples.keys())
    )
    if for_update:
        # The CLI and overlay can populate the same account concurrently.
        db.execute(
            select(1).select_from(User).filter_by(id=user_id).with_for_update()
        ).scalar_one()
        query = query.with_for_update().execution_options(populate_existing=True)
    query = query.options(
        selectinload(ChatSession.messages).selectinload(
            ChatMessage.chat_message_feedbacks
        )
    )
    existing = {c.id: c for c in db.scalars(query)}
    # Read the inbox after taking the session locks so a concurrent submission
    # that committed while we waited is visible here.
    queued = set(
        db.scalars(
            select(ChatInput.recipient_session_id).where(
                ChatInput.recipient_session_id.in_(existing.keys())
            )
        )
    )
    edited = {
        key
        for key, chat in existing.items()
        if key in queued
        or not _unchanged(chat, examples[key], include_renamed=include_renamed)
    }
    return examples, existing, edited


def _gallery_state(
    examples: dict[UUID, Example], existing: dict[UUID, ChatSession], edited: set[UUID]
) -> SeedState:
    ids = [key for key in examples if key in existing and not existing[key].deleted]
    return SeedState(ids=ids, total=len(examples), kept=len(edited.intersection(ids)))


def dev_chat_status(db: Session, user_id: UUID) -> SeedState:
    return _gallery_state(*_load_gallery(db, user_id, for_update=False))


def dev_chat_history(
    db: Session, user_id: UUID, action: Literal["seed", "clear", "status"]
) -> SeedState:
    """One private gallery per local user. Never clear a continued or renamed chat."""
    if action == "status":
        return dev_chat_status(db, user_id)
    result = change_gallery__no_commit(db, user_id, action)
    db.commit()
    return result


def change_gallery__no_commit(
    db: Session,
    user_id: UUID,
    action: Literal["seed", "clear"],
    *,
    include_renamed: bool = False,
) -> SeedState:
    examples, existing, edited = _load_gallery(
        db, user_id, for_update=True, include_renamed=include_renamed
    )
    now = datetime.now(timezone.utc)
    for i, (key, example) in enumerate(examples.items()):
        chat = existing.get(key)
        if chat is None:
            if action == "seed":
                chat = create_chat_session__no_commit(
                    db, example.name, user_id, DEFAULT_PERSONA_ID, session_id=key
                )
                _write_chat(db, chat, example, now - timedelta(minutes=2 * i + 1))
                existing[key] = chat
        elif key not in edited:
            if include_renamed:
                chat.description = example.name
            chat.deleted = action == "clear"
    return _gallery_state(examples, existing, edited)
