from collections.abc import Generator
from unittest.mock import patch
from uuid import UUID

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from onyx.agents.models import MessageDelivery
from onyx.configs.constants import (
    MessageType,
)
from onyx.db.chat import (
    create_chat_session,
    create_chat_session__no_commit,
    create_new_chat_message,
    get_or_create_root_message,
    reserve_chat_response_ids,
    set_as_latest_chat_message,
    set_chat_session_use_chrome,
    set_preferred_response,
    update_chat_session,
)
from onyx.db.chat_inputs import submit_human_message__no_commit
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import ChatSessionSharedStatus
from onyx.db.feedback import create_chat_message_feedback
from onyx.db.models import ChatMessageFeedback, ChatSession, User
from onyx.db.projects import create_user_project__no_commit
from onyx.db.seeding import chat_history_seeding as seeding
from onyx.db.seeding import environment
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.projects.api import move_chat_session, remove_chat_session
from onyx.server.features.projects.models import ChatSessionRequest
from onyx.server.query_and_chat.chat_backend import _session_messages_and_packets
from onyx.server.query_and_chat.dev_examples import add_example_steps
from onyx.server.query_and_chat.models import MessageOrigin
from onyx.server.query_and_chat.streaming_models import OverallStop
from onyx.tools.models import ToolOptions
from onyx.utils.threadpool_concurrency import run_in_background, wait_on_background
from tests.external_dependency_unit.conftest import (
    create_test_user,
    wait_for_lock_waiter,
)


@pytest.fixture
def owner_id(gallery: Session) -> UUID:
    return create_test_user(gallery, "gallery", assign_default_group=False).id


@pytest.fixture
def other_id(gallery: Session) -> UUID:
    return create_test_user(gallery, "other", assign_default_group=False).id


@pytest.fixture
def gallery(db_session: Session) -> Generator[Session]:
    # The CLI and overlay commit. Keep their writes in the fixture's transaction.
    with (
        Session(db_session.connection(), join_transaction_mode="rollback_only") as db,
        patch.object(environment, "LOCAL_SEEDING", True),
    ):
        yield db


def test_seed_and_clear_are_repeatable_and_scoped_to_one_user(
    gallery: Session, owner_id: UUID, other_id: UUID
) -> None:
    # A user may already have a subset of the gallery from a previous version.
    with patch.object(
        seeding, "chat_examples", return_value=seeding.chat_examples()[-1:]
    ):
        seeding.change_gallery__no_commit(gallery, owner_id, "seed")
    first = seeding.change_gallery__no_commit(gallery, owner_id, "seed")
    assert first.ids == list(seeding.examples_by_id(owner_id))
    assert len(set(first.ids)) == first.total == len(seeding.chat_examples())
    gallery.get_one(ChatSession, first.ids[0]).deleted = True
    gallery.flush()
    again = seeding.change_gallery__no_commit(gallery, owner_id, "seed")
    assert again.ids == first.ids

    other = seeding.change_gallery__no_commit(gallery, other_id, "seed")
    assert len(other.ids) == first.total
    assert set(other.ids).isdisjoint(first.ids)
    for _ in range(2):
        cleared = seeding.change_gallery__no_commit(gallery, owner_id, "clear")
        assert cleared.ids == []
        assert cleared.kept == 0
    assert set(seeding.dev_chat_status(gallery, other_id).ids) == set(other.ids)
    restored = seeding.change_gallery__no_commit(gallery, owner_id, "seed")
    assert restored.ids == first.ids


def test_clear_preserves_personal_changes(gallery: Session, owner_id: UUID) -> None:
    seeded = seeding.change_gallery__no_commit(gallery, owner_id, "seed")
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

    cleared = seeding.change_gallery__no_commit(gallery, owner_id, "clear")
    assert cleared.kept == 4
    assert seeding.dev_chat_status(gallery, owner_id).kept == 4
    assert not shared.deleted
    assert not rated.deleted
    assert not renamed.deleted
    assert not continued.deleted
    seeding.change_gallery__no_commit(gallery, owner_id, "seed")
    assert renamed.description == "My notes"
    assert any(m.message == "My follow-up" for m in continued.messages)


@pytest.mark.parametrize("count", [0, 3, 4])
def test_bulk_seed_only_populates_new_sessions(
    gallery: Session, owner_id: UUID, other_id: UUID, count: int
) -> None:
    existing = create_chat_session__no_commit(gallery, "Existing", other_id, None)
    original = existing.time_created, existing.time_updated
    own = select(ChatSession).where(ChatSession.user_id == owner_id)
    before = set(gallery.scalars(own.with_only_columns(ChatSession.id)))
    with patch.object(
        seeding,
        "get_session_with_current_tenant",
        return_value=Session(
            gallery.connection(), join_transaction_mode="rollback_only"
        ),
    ):
        seeding.seed_chat_history(2, count, 0, user_id=owner_id)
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


def test_partial_answers_keep_their_own_stop_reason(
    gallery: Session, owner_id: UUID
) -> None:
    seeding.change_gallery__no_commit(gallery, owner_id, "seed")
    for key, example in seeding.examples_by_id(owner_id).items():
        if example.name not in ("Partial model comparisons", "Recovered retries"):
            continue
        details, packets = _session_messages_and_packets(gallery, key, owner_id)
        assistants = [m for m in details if m.message_type == MessageType.ASSISTANT]
        add_example_steps(
            key,
            gallery.get_one(ChatSession, key).time_created,
            owner_id,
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


def test_rename_rechecks_deletion_after_waiting_for_clear(db_session: Session) -> None:
    chat = create_chat_session(db_session, "Original", None, None)
    chat_id = chat.id

    def rename() -> None:
        with get_session_with_current_tenant() as db:
            update_chat_session(db, None, chat_id, description="Too late")

    try:
        chat.deleted = True
        db_session.flush()
        pending = run_in_background(rename)
        try:
            wait_for_lock_waiter(db_session)
        finally:
            db_session.commit()
        with pytest.raises(ValueError, match="deleted"):
            wait_on_background(pending)
        db_session.refresh(chat)
        assert chat.description == "Original"
    finally:
        db_session.delete(chat)
        db_session.commit()


def test_clear_refreshes_a_cached_name(gallery: Session, owner_id: UUID) -> None:
    seeded = seeding.change_gallery__no_commit(gallery, owner_id, "seed")
    cached = gallery.get_one(ChatSession, seeded.ids[0])
    with Session(gallery.connection(), join_transaction_mode="rollback_only") as editor:
        update_chat_session(editor, owner_id, cached.id, description="Keep me")
    cleared = seeding.change_gallery__no_commit(gallery, owner_id, "clear")
    assert cleared.ids == [cached.id]
    assert cached.description == "Keep me"


def _queue_followup(db: Session, chat_id: UUID) -> None:
    submit_human_message__no_commit(
        db,
        chat_id,
        message="Check the figures",
        delivery=MessageDelivery.QUEUE,
        target_response_id=None,
        turn_preparing=False,
        mentions=[],
    )


def test_clear_preserves_queued_followup(gallery: Session, owner_id: UUID) -> None:
    seeded = seeding.change_gallery__no_commit(gallery, owner_id, "seed")
    chat_id = seeded.ids[0]
    _queue_followup(gallery, chat_id)
    gallery.commit()
    cleared = seeding.change_gallery__no_commit(gallery, owner_id, "clear")
    assert cleared.ids == [chat_id]
    assert cleared.kept == 1


@pytest.mark.parametrize("prefer", [True, False])
def test_clear_preserves_selected_answer(
    gallery: Session, owner_id: UUID, prefer: bool
) -> None:
    seeding.change_gallery__no_commit(gallery, owner_id, "seed")
    chat_id = next(
        key
        for key, example in seeding.examples_by_id(owner_id).items()
        if example.compare and example.alternative is not None
    )
    chat = gallery.get_one(ChatSession, chat_id)
    _, question, first, second, *_ = sorted(chat.messages, key=lambda m: m.id)
    # Choosing the default answer records a preference without moving the branch.
    if prefer:
        set_preferred_response(gallery, question.id, second.id)
    else:
        set_as_latest_chat_message(first, owner_id, gallery)
    cleared = seeding.change_gallery__no_commit(gallery, owner_id, "clear")
    assert cleared.ids == [chat_id]
    assert cleared.kept == 1


@pytest.mark.parametrize("edit", ["feedback", "queue", "selection", "reservation"])
def test_message_edits_recheck_deletion_after_clear(
    db_session: Session, edit: str
) -> None:
    chat = create_chat_session(db_session, "Original", None, None)
    chat_id = chat.id
    root = get_or_create_root_message(chat_id, db_session)
    question = create_new_chat_message(
        chat_id, root, "Question", 1, MessageType.USER, db_session
    )
    answer_id = create_new_chat_message(
        chat_id, question, "Answer", 1, MessageType.ASSISTANT, db_session
    ).id
    question_id = question.id

    def write() -> None:
        with get_session_with_current_tenant() as db:
            # The endpoint can have loaded the session before Clear committed.
            cached = db.get_one(ChatSession, chat_id)
            assert not cached.deleted
            if edit == "feedback":
                create_chat_message_feedback(None, "Useful", answer_id, None, db)
            elif edit == "reservation":
                reserve_chat_response_ids(db, chat_id, question_id, ["test"])
            elif edit == "queue":
                _queue_followup(db, chat_id)
            else:
                set_preferred_response(db, question_id, answer_id)

    try:
        chat.deleted = True
        db_session.flush()
        pending = run_in_background(write)
        try:
            wait_for_lock_waiter(db_session)
        finally:
            db_session.commit()
        with pytest.raises(OnyxError, match="Chat session not found"):
            wait_on_background(pending)
    finally:
        db_session.execute(delete(ChatSession).where(ChatSession.id == chat_id))
        db_session.commit()


@pytest.mark.parametrize("move", [True, False])
def test_project_edits_recheck_deletion_after_clear(
    gallery: Session, owner_id: UUID, move: bool
) -> None:
    owner = gallery.get_one(User, owner_id)
    project = create_user_project__no_commit("Notes", owner_id, gallery)
    seeded = seeding.change_gallery__no_commit(gallery, owner_id, "seed")
    chat = gallery.get_one(ChatSession, seeded.ids[0])
    request = ChatSessionRequest(chat_session_id=str(chat.id))
    with Session(gallery.connection(), join_transaction_mode="rollback_only") as other:
        seeding.change_gallery__no_commit(other, owner_id, "clear")
        other.commit()
    assert not chat.deleted
    with pytest.raises(OnyxError, match="Chat session not found") as exc:
        if move:
            move_chat_session(project.id, request, owner, gallery)
        else:
            remove_chat_session(request, owner, gallery)
    assert exc.value.error_code == OnyxErrorCode.SESSION_NOT_FOUND


def test_slack_feedback_outlives_the_chat(
    gallery: Session, owner_id: UUID, other_id: UUID
) -> None:
    chat = create_chat_session(gallery, "Slack answer", owner_id, None)
    root = get_or_create_root_message(chat.id, gallery)
    answer = create_new_chat_message(
        chat.id, root, "Answer", 1, MessageType.ASSISTANT, gallery
    )
    chat.deleted = True
    gallery.commit()
    with patch("onyx.db.feedback.emit_feedback"):
        with pytest.raises(ValueError, match="does not belong"):
            create_chat_message_feedback(
                True, "", answer.id, other_id, gallery, origin=MessageOrigin.SLACKBOT
            )
        create_chat_message_feedback(
            True, "", answer.id, owner_id, gallery, origin=MessageOrigin.SLACKBOT
        )
    assert answer.chat_message_feedbacks[0].is_positive
    assert chat.deleted


def test_project_edits_require_owned_roots_but_internal_reservations_allow_children(
    gallery: Session, owner_id: UUID, other_id: UUID
) -> None:
    owner = gallery.get_one(User, owner_id)
    project = create_user_project__no_commit("Notes", owner_id, gallery)
    owned = create_chat_session(gallery, "Mine", owner_id, None)
    other = create_chat_session(gallery, "Other", other_id, None)
    unowned = create_chat_session(gallery, "Unowned", None, None)
    parent = get_or_create_root_message(owned.id, gallery)
    child = ChatSession(user_id=owner_id, spawned_by_message_id=parent.id)
    gallery.add(child)
    gallery.flush()
    for chat in (other, unowned, child):
        request = ChatSessionRequest(chat_session_id=str(chat.id))
        with pytest.raises(OnyxError, match="Chat session not found") as exc:
            move_chat_session(project.id, request, owner, gallery)
        assert exc.value.error_code == OnyxErrorCode.SESSION_NOT_FOUND
        assert chat.project_id is None

    request = ChatSessionRequest(chat_session_id=str(owned.id))
    move_chat_session(project.id, request, owner, gallery)
    assert owned.project_id == project.id
    remove_chat_session(request, owner, gallery)
    assert owned.project_id is None
    root = get_or_create_root_message(child.id, gallery)
    assert len(reserve_chat_response_ids(gallery, child.id, root.id, ["test"])) == 1


def test_clear_keeps_saved_session_settings(gallery: Session, owner_id: UUID) -> None:
    seeded = seeding.change_gallery__no_commit(gallery, owner_id, "seed")
    chrome, sandbox, model, temperature, tools = [
        gallery.get_one(ChatSession, key) for key in seeded.ids[:5]
    ]
    set_chat_session_use_chrome(gallery, chrome.id, owner_id, True)
    set_chat_session_use_chrome(gallery, sandbox.id, owner_id, False)
    model.current_alternate_model = "custom-model"
    temperature.temperature_override = 0.0
    tools.tool_options = ToolOptions()
    gallery.commit()
    for action in ("status", "clear", "seed"):
        state = (
            seeding.dev_chat_status(gallery, owner_id)
            if action == "status"
            else seeding.change_gallery__no_commit(gallery, owner_id, action)
        )
        assert state.kept == 5
        if action == "clear":
            assert state.ids == seeded.ids[:5]
    assert chrome.use_chrome is True
    assert sandbox.use_chrome is False


def test_cleared_chat_cannot_enable_chrome(gallery: Session, owner_id: UUID) -> None:
    seeded = seeding.change_gallery__no_commit(gallery, owner_id, "seed")
    seeding.change_gallery__no_commit(gallery, owner_id, "clear")
    with pytest.raises(OnyxError, match="Chat session not found"):
        set_chat_session_use_chrome(gallery, seeded.ids[0], owner_id, True)


def test_gallery_rejects_service_accounts_with_chat_access(gallery: Session) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from onyx.auth.permissions import has_global_permission
    from onyx.auth.users import optional_user
    from onyx.db.engine.sql_engine import get_session
    from onyx.db.enums import AccountType, Permission
    from onyx.error_handling.exceptions import register_onyx_exception_handlers
    from onyx.server.query_and_chat.dev_examples import router

    user = create_test_user(
        gallery, "service", account_type=AccountType.SERVICE_ACCOUNT
    )
    assert has_global_permission(user, Permission.WRITE_CHAT)
    app = FastAPI()
    app.include_router(router)
    register_onyx_exception_handlers(app)
    app.dependency_overrides[optional_user] = lambda: user
    app.dependency_overrides[get_session] = lambda: gallery
    with TestClient(app) as client:
        assert client.get("/dev/workspace").status_code == 403
        for action in ("seed", "clear"):
            result = client.post(
                "/dev/workspace",
                json={
                    "revision": None,
                    "scope": "chats",
                    "action": action,
                    "preset": "populated",
                },
            )
            assert result.status_code == 403
