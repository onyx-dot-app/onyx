"""Usage reads and adds against a real Postgres: which tenant_usage_counter
periods share a row, exact sums, adds from many sessions at once, and the
per-user counts of images the chat image tool saved and of messages sent."""

import base64
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from io import BytesIO
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from onyx.configs.constants import DocumentSource, FileOrigin, MessageType
from onyx.connectors.models import InputType
from onyx.db.chat import (
    create_chat_session__no_commit,
    create_new_chat_message,
    get_or_create_root_message,
    reserve_chat_response_ids,
)
from onyx.db.chat_inputs import fail_response_start__no_commit
from onyx.db.connector import create_connector
from onyx.db.connector_credential_pair import add_credential_to_connector
from onyx.db.credentials import create_credential
from onyx.db.engine.sql_engine import get_session_with_tenant
from onyx.db.enums import (
    AccessType,
    ConnectorCredentialPairStatus,
    ProcessingMode,
    WindowAnchor,
)
from onyx.db.models import (
    ChatMessage,
    ChatSession,
    Connector,
    ConnectorCredentialPair,
    Credential,
    TenantUsageCounter,
    User,
)
from onyx.db.usage import (
    UsageLimitExceededError,
    UsagePeriod,
    UsageType,
    check_usage_limit,
    count_connectors,
    count_deep_research_runs,
    count_generated_images,
    count_stored_upload_bytes,
    count_user_messages,
    get_usage,
    increment_usage,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.constants import CONTENT_SHA256_METADATA_KEY
from onyx.file_store.file_store import get_default_file_store
from onyx.file_store.utils import save_chat_output_file, save_files
from onyx.server import usage_limits
from onyx.server.documents import cc_pair as cc_pair_api
from onyx.server.documents.cc_pair import update_cc_pair_status
from onyx.server.documents.models import (
    CCStatusUpdateRequest,
    ConnectorBase,
    CredentialBase,
)
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.conftest import create_test_user, delete_test_user


@pytest.fixture
def start() -> Generator[datetime, None, None]:
    """A period start no other test or real usage uses, removed afterwards."""
    start = datetime(2001, 1, 1, tzinfo=timezone.utc) + timedelta(
        seconds=uuid4().int % 10**8
    )
    yield start
    with get_session_with_tenant(
        tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
    ) as session:
        session.execute(
            # Every add in this file uses exactly this start.
            delete(TenantUsageCounter).where(TenantUsageCounter.window_start == start)
        )
        session.commit()


def _week(start: datetime) -> UsagePeriod:
    return UsagePeriod(
        anchor=WindowAnchor.CALENDAR, start=start, end=start + timedelta(days=7)
    )


def _rows(db_session: Session, start: datetime) -> int:
    return db_session.execute(
        select(func.count())
        .select_from(TenantUsageCounter)
        .where(TenantUsageCounter.window_start == start)
    ).scalar_one()


def test_adds_up_in_one_row_per_usage_type_and_period(
    db_session: Session, start: datetime
) -> None:
    week = _week(start)
    increment_usage(db_session, UsageType.LLM_COST, 10.5, week)
    increment_usage(db_session, UsageType.LLM_COST, 4, week)
    increment_usage(db_session, UsageType.CHUNKS_INDEXED, 300, week)
    db_session.commit()

    assert get_usage(db_session, UsageType.LLM_COST, week) == 14.5
    assert get_usage(db_session, UsageType.CHUNKS_INDEXED, week) == 300
    assert get_usage(db_session, UsageType.API_CALLS, week) == 0
    assert _rows(db_session, start) == 2


def test_periods_with_the_same_start_stay_apart(
    db_session: Session, start: datetime
) -> None:
    week = _week(start)
    never_ends = UsagePeriod(anchor=WindowAnchor.CALENDAR, start=start)
    increment_usage(db_session, UsageType.CHUNKS_INDEXED, 1, week)
    increment_usage(db_session, UsageType.CHUNKS_INDEXED, 2, never_ends)
    db_session.commit()

    assert get_usage(db_session, UsageType.CHUNKS_INDEXED, week) == 1
    assert get_usage(db_session, UsageType.CHUNKS_INDEXED, never_ends) == 2


def test_a_period_that_never_ends_keeps_one_row(
    db_session: Session, start: datetime
) -> None:
    never_ends = UsagePeriod(anchor=WindowAnchor.CALENDAR, start=start)
    for _ in range(3):
        increment_usage(db_session, UsageType.CHUNKS_INDEXED, 5, never_ends)
    db_session.commit()

    assert get_usage(db_session, UsageType.CHUNKS_INDEXED, never_ends) == 15
    assert _rows(db_session, start) == 1


def test_a_period_that_never_ends_differs_from_every_real_end(
    db_session: Session,
) -> None:
    """A never-ending period and a period that ends at the epoch, both from the
    same start, keep their own rows."""
    start = datetime(1969, 12, 31, tzinfo=timezone.utc)
    never_ends = UsagePeriod(anchor=WindowAnchor.CALENDAR, start=start)
    ends_at_epoch = UsagePeriod(
        anchor=WindowAnchor.CALENDAR, start=start, end=start + timedelta(days=1)
    )
    try:
        increment_usage(db_session, UsageType.CHUNKS_INDEXED, 1, never_ends)
        increment_usage(db_session, UsageType.CHUNKS_INDEXED, 2, ends_at_epoch)
        db_session.commit()

        assert get_usage(db_session, UsageType.CHUNKS_INDEXED, never_ends) == 1
        assert get_usage(db_session, UsageType.CHUNKS_INDEXED, ends_at_epoch) == 2
    finally:
        db_session.rollback()
        db_session.execute(
            delete(TenantUsageCounter).where(TenantUsageCounter.window_start == start)
        )
        db_session.commit()


def test_the_same_instant_in_another_timezone_is_the_same_period(
    db_session: Session, start: datetime
) -> None:
    ist = timezone(timedelta(hours=5, minutes=30))
    increment_usage(db_session, UsageType.API_CALLS, 1, _week(start))
    increment_usage(db_session, UsageType.API_CALLS, 1, _week(start.astimezone(ist)))
    db_session.commit()

    assert get_usage(db_session, UsageType.API_CALLS, _week(start)) == 2
    assert _rows(db_session, start) == 1


def test_many_small_amounts_sum_exactly(db_session: Session, start: datetime) -> None:
    week = _week(start)
    for _ in range(1000):
        increment_usage(db_session, UsageType.LLM_COST, 0.01, week)
    db_session.commit()

    assert get_usage(db_session, UsageType.LLM_COST, week) == 10.0


def test_check_reads_the_period_it_is_given(
    db_session: Session, start: datetime
) -> None:
    week = _week(start)
    increment_usage(db_session, UsageType.API_CALLS, 10, week)
    db_session.commit()

    check_usage_limit(db_session, UsageType.API_CALLS, 10, period=week)
    with pytest.raises(UsageLimitExceededError):
        check_usage_limit(
            db_session, UsageType.API_CALLS, 10, pending_amount=1, period=week
        )
    # The next week has nothing yet.
    check_usage_limit(
        db_session,
        UsageType.API_CALLS,
        10,
        pending_amount=10,
        period=_week(start + timedelta(days=7)),
    )


def test_concurrent_adds_are_not_lost(db_session: Session, start: datetime) -> None:
    week = _week(start)
    writers, adds_each = 8, 25

    def add_many() -> None:
        for _ in range(adds_each):
            with get_session_with_tenant(
                tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
            ) as session:
                increment_usage(session, UsageType.API_CALLS, 1, week)
                session.commit()

    with ThreadPoolExecutor(max_workers=writers) as pool:
        for future in [pool.submit(add_many) for _ in range(writers)]:
            future.result()

    assert get_usage(db_session, UsageType.API_CALLS, week) == writers * adds_each
    assert _rows(db_session, start) == 1


# The PNG signature is enough for the saved file's type.
_PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16).decode()


@pytest.fixture
def users(
    db_session: Session,
    initialize_file_store: None,  # noqa: ARG001
) -> Generator[tuple[User, User, list[str]], None, None]:
    """Two users and the IDs of the files a test saves for them."""
    owner = create_test_user(db_session, "image-owner", assign_default_group=False)
    other = create_test_user(db_session, "image-other", assign_default_group=False)
    file_ids: list[str] = []
    yield owner, other, file_ids
    db_session.rollback()
    for file_id in file_ids:
        get_default_file_store().delete_file(file_id, error_on_missing=False)
    session_ids = select(ChatSession.id).where(
        ChatSession.user_id.in_([owner.id, other.id])
    )
    # Sessions and messages point at messages (spawning message, parent,
    # latest child), so unlink everything before deleting messages, then
    # the sessions.
    db_session.execute(
        update(ChatSession)
        .where(ChatSession.id.in_(session_ids))
        .values(spawned_by_message_id=None)
    )
    db_session.execute(
        update(ChatMessage)
        .where(ChatMessage.chat_session_id.in_(session_ids))
        .values(
            parent_message_id=None,
            latest_child_message_id=None,
            preferred_response_id=None,
        )
    )
    db_session.execute(
        delete(ChatMessage).where(ChatMessage.chat_session_id.in_(session_ids))
    )
    db_session.execute(
        delete(ChatSession).where(ChatSession.user_id.in_([owner.id, other.id]))
    )
    db_session.commit()
    delete_test_user(db_session, owner, other)


def _save_images(file_ids: list[str], session: ChatSession, count: int) -> None:
    """Save images the way the image tool does after generating them."""
    file_ids.extend(save_files(base64_files=[_PNG] * count, chat_session_id=session.id))


def test_counts_the_images_saved_in_the_users_own_sessions(
    db_session: Session, users: tuple[User, User, list[str]]
) -> None:
    owner, other, file_ids = users
    first = create_chat_session__no_commit(db_session, None, owner.id, None)
    second = create_chat_session__no_commit(db_session, None, owner.id, None)
    others = create_chat_session__no_commit(db_session, None, other.id, None)
    db_session.commit()
    _save_images(file_ids, first, 2)
    _save_images(file_ids, second, 1)
    _save_images(file_ids, others, 1)
    # A code interpreter output shares the origin but is not a generated image.
    file_ids.append(
        save_chat_output_file(
            b"x,y",
            display_name="chart.csv",
            file_type="text/csv",
            chat_session_id=second.id,
        )
    )

    assert count_generated_images(db_session, owner.id) == 3
    assert count_generated_images(db_session, other.id) == 1


def test_a_chat_marked_deleted_still_counts(
    db_session: Session, users: tuple[User, User, list[str]]
) -> None:
    owner, _, file_ids = users
    session = create_chat_session__no_commit(db_session, None, owner.id, None)
    db_session.commit()
    _save_images(file_ids, session, 2)
    session.deleted = True
    db_session.commit()

    assert count_generated_images(db_session, owner.id) == 2


def test_a_user_without_images_counts_zero(
    db_session: Session, users: tuple[User, User, list[str]]
) -> None:
    owner, _, _ = users
    assert count_generated_images(db_session, owner.id) == 0


def _send(db_session: Session, session: ChatSession, text: str) -> None:
    """Save a question and its answer the way a chat turn does."""
    parent = get_or_create_root_message(session.id, db_session)
    question = create_new_chat_message(
        session.id, parent, text, 1, MessageType.USER, db_session, commit=False
    )
    create_new_chat_message(
        session.id, question, f"re: {text}", 1, MessageType.ASSISTANT, db_session
    )


def test_counts_the_questions_in_the_users_own_chats(
    db_session: Session, users: tuple[User, User, list[str]]
) -> None:
    owner, other, _ = users
    first = create_chat_session__no_commit(db_session, None, owner.id, None)
    second = create_chat_session__no_commit(db_session, None, owner.id, None)
    others = create_chat_session__no_commit(db_session, None, other.id, None)
    db_session.commit()
    _send(db_session, first, "one")
    _send(db_session, first, "two")
    _send(db_session, second, "three")
    _send(db_session, others, "theirs")

    assert count_user_messages(db_session, owner.id) == 3
    assert count_user_messages(db_session, other.id) == 1


def test_an_agents_chat_does_not_count(
    db_session: Session, users: tuple[User, User, list[str]]
) -> None:
    """A turn spawns chats for its agents; their questions are the agents'
    tasks, not the user's messages."""
    owner, _, _ = users
    session = create_chat_session__no_commit(db_session, None, owner.id, None)
    db_session.commit()
    _send(db_session, session, "research this")
    question = get_or_create_root_message(session.id, db_session).latest_child_message
    assert question is not None
    agents = create_chat_session__no_commit(db_session, None, owner.id, None)
    agents.spawned_by_message_id = question.id
    db_session.commit()
    _send(db_session, agents, "agent task")

    assert count_user_messages(db_session, owner.id) == 1


def test_a_user_without_messages_counts_zero(
    db_session: Session, users: tuple[User, User, list[str]]
) -> None:
    owner, _, _ = users
    assert count_user_messages(db_session, owner.id) == 0


def _start_run(
    db_session: Session,
    session: ChatSession,
    text: str,
    deep_research: bool = True,
    clarification: bool = False,
) -> int:
    """Save a question and reserve its answer the way a turn does. Returns the
    answer's id."""
    parent = get_or_create_root_message(session.id, db_session)
    question = create_new_chat_message(
        session.id, parent, text, 1, MessageType.USER, db_session, commit=False
    )
    (answer_id,) = reserve_chat_response_ids(
        db_session, session.id, question.id, ["Test"], deep_research=deep_research
    )
    if clarification:
        db_session.get_one(ChatMessage, answer_id).is_clarification = True
        db_session.commit()
    return answer_id


def test_counts_the_deep_research_runs_in_the_users_own_chats(
    db_session: Session, users: tuple[User, User, list[str]]
) -> None:
    owner, other, _ = users
    mine = create_chat_session__no_commit(db_session, None, owner.id, None)
    theirs = create_chat_session__no_commit(db_session, None, other.id, None)
    db_session.commit()
    _start_run(db_session, mine, "research one")
    _start_run(db_session, mine, "research two")
    _start_run(db_session, mine, "a plain question", deep_research=False)
    # A deep research turn that only asked a clarifying question is not a run.
    _start_run(db_session, mine, "unclear", clarification=True)
    _start_run(db_session, theirs, "their research")

    assert count_deep_research_runs(db_session, owner.id) == 2
    assert count_deep_research_runs(db_session, other.id) == 1


def test_an_agents_research_chat_does_not_count_as_a_run(
    db_session: Session, users: tuple[User, User, list[str]]
) -> None:
    owner, _, _ = users
    session = create_chat_session__no_commit(db_session, None, owner.id, None)
    db_session.commit()
    _start_run(db_session, session, "research")
    question = get_or_create_root_message(session.id, db_session).latest_child_message
    assert question is not None
    agents = create_chat_session__no_commit(db_session, None, owner.id, None)
    agents.spawned_by_message_id = question.id
    db_session.commit()
    _start_run(db_session, agents, "agent task")

    assert count_deep_research_runs(db_session, owner.id) == 1


def test_a_run_that_never_started_does_not_count(
    db_session: Session, users: tuple[User, User, list[str]]
) -> None:
    """A queued question reserves its answer before the checks; a failed
    check records the answer as never started, and no research happened."""
    owner, _, _ = users
    session = create_chat_session__no_commit(db_session, None, owner.id, None)
    db_session.commit()
    answer_id = _start_run(db_session, session, "research")
    assert count_deep_research_runs(db_session, owner.id) == 1

    fail_response_start__no_commit(db_session, answer_id, "Refused.")
    db_session.commit()

    assert count_deep_research_runs(db_session, owner.id) == 0


@pytest.fixture
def admin(db_session: Session) -> Generator[User, None, None]:
    """An admin whose connectors are removed afterwards."""
    user = create_test_user(db_session, "cap-admin", is_admin=True)
    yield user
    db_session.rollback()
    credential_ids = select(Credential.id).where(Credential.user_id == user.id)
    pairs = db_session.scalars(
        select(ConnectorCredentialPair).where(
            ConnectorCredentialPair.credential_id.in_(credential_ids)
        )
    ).all()
    connector_ids = [pair.connector_id for pair in pairs]
    for pair in pairs:
        db_session.delete(pair)
    db_session.flush()
    db_session.execute(delete(Connector).where(Connector.id.in_(connector_ids)))
    db_session.execute(delete(Credential).where(Credential.id.in_(credential_ids)))
    db_session.commit()
    delete_test_user(db_session, user)


def _add_connector(
    db_session: Session,
    admin: User,
    name: str,
    processing_mode: ProcessingMode = ProcessingMode.REGULAR,
    connector_cap: int | None = None,
) -> None:
    """Set up a connector the way the admin routes do."""
    connector_id = create_connector(
        db_session,
        ConnectorBase(
            name=name,
            source=DocumentSource.MOCK_CONNECTOR,
            input_type=InputType.LOAD_STATE,
            connector_specific_config={},
        ),
    ).id
    credential = create_credential(
        CredentialBase(
            credential_json={}, admin_public=True, source=DocumentSource.MOCK_CONNECTOR
        ),
        admin,
        db_session,
    )
    try:
        response = add_credential_to_connector(
            db_session=db_session,
            user=admin,
            connector_id=connector_id,
            credential_id=credential.id,
            cc_pair_name=name,
            access_type=AccessType.PUBLIC,
            manage_access={},
            processing_mode=processing_mode,
            connector_cap=connector_cap,
        )
    except UsageLimitExceededError:
        # As the routes do: a refused pair leaves no connector or credential.
        db_session.rollback()
        db_session.execute(delete(Connector).where(Connector.id == connector_id))
        db_session.execute(delete(Credential).where(Credential.id == credential.id))
        db_session.commit()
        raise
    assert response.success, response.message


def test_counts_the_connectors_the_admins_set_up(
    db_session: Session, admin: User
) -> None:
    """Pairs being deleted and Craft's raw-binary pairs are not connectors."""
    before = count_connectors(db_session)
    _add_connector(db_session, admin, "cap one")
    _add_connector(db_session, admin, "cap two")
    assert count_connectors(db_session) == before + 2
    _add_connector(db_session, admin, "cap craft", ProcessingMode.RAW_BINARY)
    assert count_connectors(db_session) == before + 2
    _add_connector(db_session, admin, "cap going")
    assert count_connectors(db_session) == before + 3
    db_session.execute(
        update(ConnectorCredentialPair)
        .where(ConnectorCredentialPair.name == "cap going")
        .values(status=ConnectorCredentialPairStatus.DELETING)
    )
    db_session.commit()

    assert count_connectors(db_session) == before + 2


def test_the_cap_holds_when_two_admins_create_at_once(
    db_session: Session, admin: User
) -> None:
    """Two inserts racing for the last place: the pair insert serialises on
    the tenant and counts inside its transaction, so exactly one succeeds."""
    cap = count_connectors(db_session) + 1
    outcomes: list[str] = []

    def add(name: str) -> str:
        with get_session_with_tenant(
            tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
        ) as session:
            user = session.get_one(User, admin.id)
            try:
                _add_connector(session, user, name, connector_cap=cap)
            except UsageLimitExceededError:
                return "refused"
            return "created"

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(add, "race one"), pool.submit(add, "race two")]
        outcomes = [future.result() for future in futures]

    assert sorted(outcomes) == ["created", "refused"]
    assert count_connectors(db_session) == cap


def test_resuming_a_deleting_connector_takes_a_slot(
    db_session: Session, admin: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pair being deleted frees its slot, so the route that resumes it
    takes the slot again: refused at the cap, allowed with room."""
    _add_connector(db_session, admin, "cap resumed")
    pair = db_session.scalars(
        select(ConnectorCredentialPair).where(
            ConnectorCredentialPair.name == "cap resumed"
        )
    ).one()
    pair.status = ConnectorCredentialPairStatus.DELETING
    db_session.commit()
    at_cap = count_connectors(db_session)
    monkeypatch.setattr(usage_limits, "IS_PLAYGROUND", True)
    monkeypatch.setattr(cc_pair_api, "client_app", MagicMock())
    resume = CCStatusUpdateRequest(status=ConnectorCredentialPairStatus.ACTIVE)

    monkeypatch.setattr(cc_pair_api, "playground_cap", lambda _type, _tenant: at_cap)
    with pytest.raises(OnyxError) as refused:
        update_cc_pair_status(pair.id, resume, user=admin, db_session=db_session)
    assert refused.value.error_code == OnyxErrorCode.RATE_LIMITED
    db_session.rollback()
    db_session.refresh(pair)
    assert pair.status == ConnectorCredentialPairStatus.DELETING

    monkeypatch.setattr(
        cc_pair_api, "playground_cap", lambda _type, _tenant: at_cap + 1
    )
    update_cc_pair_status(pair.id, resume, user=admin, db_session=db_session)
    db_session.refresh(pair)
    assert pair.status == ConnectorCredentialPairStatus.ACTIVE


# ---------------------------------------------------------------------------
# Stored upload bytes
# ---------------------------------------------------------------------------


@pytest.fixture
def saved_files() -> Generator[list[str], None, None]:
    """File ids a test saves; deleted afterwards."""
    file_ids: list[str] = []
    yield file_ids
    file_store = get_default_file_store()
    for file_id in file_ids:
        file_store.delete_file(file_id)


def _save(
    saved_files: list[str],
    size: int,
    origin: FileOrigin,
    metadata: dict[str, str] | None = None,
) -> str:
    file_id = get_default_file_store().save_file(
        content=BytesIO(b"x" * size),
        display_name="upload.txt",
        file_origin=origin,
        file_type="text/plain",
        file_metadata=metadata,
    )
    saved_files.append(file_id)
    return file_id


def test_counts_uploaded_files_only(
    db_session: Session, saved_files: list[str]
) -> None:
    """User files and marked connector uploads count; a file a connector saves
    while indexing and a generated image do not. A delete lowers the total."""
    before = count_stored_upload_bytes(db_session)
    chat_file = _save(saved_files, 100, FileOrigin.USER_FILE)
    # ``upload_files`` marks every connector upload with its sha256.
    _save(saved_files, 20, FileOrigin.CONNECTOR, {CONTENT_SHA256_METADATA_KEY: "a"})
    _save(
        saved_files,
        3,
        FileOrigin.CONNECTOR_FILE_UPLOAD,
        {CONTENT_SHA256_METADATA_KEY: "b"},
    )
    _save(saved_files, 4000, FileOrigin.CONNECTOR)
    _save(saved_files, 5000, FileOrigin.CHAT_IMAGE_GEN)

    assert count_stored_upload_bytes(db_session) == before + 123

    get_default_file_store().delete_file(chat_file)
    saved_files.remove(chat_file)
    assert count_stored_upload_bytes(db_session) == before + 23
