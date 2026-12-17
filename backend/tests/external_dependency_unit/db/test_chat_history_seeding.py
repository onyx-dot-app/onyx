from collections.abc import Generator
from unittest.mock import patch
from uuid import UUID

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.configs.constants import (
    ANONYMOUS_USER_UUID,
    NO_AUTH_PLACEHOLDER_USER_UUID,
    MessageType,
)
from onyx.db.chat import create_chat_session__no_commit, create_new_chat_message
from onyx.db.enums import ChatSessionSharedStatus
from onyx.db.models import ChatMessageFeedback, ChatSession
from onyx.db.seeding import chat_history_seeding as seeding
from onyx.server.query_and_chat.chat_backend import _session_messages_and_packets
from onyx.server.query_and_chat.dev_examples import add_example_steps
from onyx.server.query_and_chat.streaming_models import OverallStop

_OWNER = UUID(NO_AUTH_PLACEHOLDER_USER_UUID)
_OTHER = UUID(ANONYMOUS_USER_UUID)


@pytest.fixture
def gallery(db_session: Session) -> Generator[Session]:
    # The CLI and overlay commit. Keep their writes in the fixture's transaction.
    with (
        Session(db_session.connection(), join_transaction_mode="rollback_only") as db,
        patch.object(seeding, "LOCAL_SEEDING", True),
    ):
        yield db


def test_seed_and_clear_are_repeatable_and_scoped_to_one_user(gallery: Session) -> None:
    # A user may already have a subset of the gallery from a previous version.
    with patch.object(
        seeding, "chat_examples", return_value=seeding.chat_examples()[-1:]
    ):
        seeding.dev_chat_history(gallery, _OWNER, "seed")
    first = seeding.dev_chat_history(gallery, _OWNER, "seed")
    assert first.ids == list(seeding.examples_by_id(_OWNER))
    assert len(set(first.ids)) == first.total == len(seeding.chat_examples())
    gallery.get_one(ChatSession, first.ids[0]).deleted = True
    gallery.flush()
    again = seeding.dev_chat_history(gallery, _OWNER, "seed")
    assert again.ids == first.ids

    other = seeding.dev_chat_history(gallery, _OTHER, "seed")
    assert len(other.ids) == first.total
    assert set(other.ids).isdisjoint(first.ids)
    for _ in range(2):
        cleared = seeding.dev_chat_history(gallery, _OWNER, "clear")
        assert cleared.ids == []
        assert cleared.kept == 0
    assert set(seeding.dev_chat_history(gallery, _OTHER, "status").ids) == set(
        other.ids
    )
    restored = seeding.dev_chat_history(gallery, _OWNER, "seed")
    assert restored.ids == first.ids


def test_clear_preserves_personal_changes(gallery: Session) -> None:
    seeded = seeding.dev_chat_history(gallery, _OWNER, "seed")
    shared = gallery.get_one(ChatSession, seeded.ids[2])
    shared.shared_status = ChatSessionSharedStatus.PUBLIC
    rated = gallery.get_one(ChatSession, seeded.ids[3])
    gallery.add(
        ChatMessageFeedback(
            chat_message=max(rated.messages, key=lambda m: m.id), is_positive=True
        )
    )
    renamed = gallery.get_one(ChatSession, seeded.ids[0])
    renamed.description = "My notes"
    continued = gallery.get_one(ChatSession, seeded.ids[1])
    create_new_chat_message(
        chat_session_id=continued.id,
        parent_message=max(continued.messages, key=lambda message: message.id),
        message="My follow-up",
        token_count=3,
        message_type=MessageType.USER,
        db_session=gallery,
    )

    cleared = seeding.dev_chat_history(gallery, _OWNER, "clear")
    assert cleared.kept == 4
    assert seeding.dev_chat_history(gallery, _OWNER, "status").kept == 4
    assert not shared.deleted
    assert not rated.deleted
    assert not renamed.deleted
    assert not continued.deleted
    seeding.dev_chat_history(gallery, _OWNER, "seed")
    assert renamed.description == "My notes"
    assert any(m.message == "My follow-up" for m in continued.messages)


@pytest.mark.parametrize("count", [0, 3, 4])
def test_bulk_seed_only_populates_new_sessions(gallery: Session, count: int) -> None:
    existing = create_chat_session__no_commit(gallery, "Existing", _OTHER, None)
    original = existing.time_created, existing.time_updated
    own = select(ChatSession).where(ChatSession.user_id == _OWNER)
    before = set(gallery.scalars(own.with_only_columns(ChatSession.id)))
    with patch.object(
        seeding,
        "get_session_with_current_tenant",
        return_value=Session(
            gallery.connection(), join_transaction_mode="rollback_only"
        ),
    ):
        seeding.seed_chat_history(2, count, 0, user_id=_OWNER)
    gallery.expire_all()
    assert (existing.time_created, existing.time_updated) == original
    assert existing.messages == []
    created = [chat for chat in gallery.scalars(own) if chat.id not in before]
    assert len(created) == 2
    assert len({chat.time_created for chat in created}) == len(created)
    for chat in created:
        messages = sorted(chat.messages, key=lambda m: m.id)
        assert len(messages) == count + 1
        assert messages[0].message_type == MessageType.SYSTEM
        for index, message in enumerate(messages[1:]):
            assert message.parent_message_id == messages[index].id
            assert message.message_type == (
                MessageType.USER if index % 2 == 0 else MessageType.ASSISTANT
            )
            if message.message_type == MessageType.ASSISTANT:
                assert message.model_display_name == "pytest-model"


def test_partial_answers_keep_their_own_stop_reason(gallery: Session) -> None:
    seeding.dev_chat_history(gallery, _OWNER, "seed")
    for key, example in seeding.examples_by_id(_OWNER).items():
        if example.name not in ("Partial model comparisons", "Recovered retries"):
            continue
        details, packets = _session_messages_and_packets(gallery, key, _OWNER)
        assistants = [m for m in details if m.message_type == MessageType.ASSISTANT]
        add_example_steps(
            key,
            gallery.get_one(ChatSession, key).time_created,
            _OWNER,
            details,
            packets,
        )
        assert [
            p.obj.stop_reason
            for answer, group in zip(assistants, packets, strict=True)
            if answer.model_display_name == "Model A"
            for p in group
            if isinstance(p.obj, OverallStop)
        ] == [None, "user_cancelled", None, "user_cancelled", None]
