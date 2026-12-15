"""The getting-started checklist's per-creator steps against Postgres: what
counts, what does not, and that deleting the evidence un-ticks the step. The
workspace-wide steps (source, agent, teammate) depend on every row in the
shared test database, so the playground Playwright spec checks them on a new
workspace."""

from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy.orm import Session

from onyx.configs.constants import (
    DEFAULT_PERSONA_ID,
    DocumentSource,
    FederatedConnectorSource,
    MessageType,
)
from onyx.connectors.models import InputType
from onyx.db.chat import (
    create_chat_session,
    create_new_chat_message,
    delete_chat_session,
    get_or_create_root_message,
)
from onyx.db.connector_credential_pair import (
    has_added_cc_pairs,
    has_first_index_pending_cc_pairs,
    has_indexed_added_cc_pairs,
)
from onyx.db.enums import (
    AccessType,
    ConnectorCredentialPairStatus,
    ScheduledTaskTriggerSource,
)
from onyx.db.federated import has_federated_connectors
from onyx.db.models import (
    ChatArtifact,
    ChatSession,
    Connector,
    ConnectorCredentialPair,
    Credential,
    FederatedConnector,
    ScheduledTaskRun,
    SearchDoc,
    User,
)
from onyx.db.persona import has_custom_personas
from onyx.db.playground_checklist import (
    has_asked_question,
    has_cited_own_document,
    has_published_file,
    has_scheduled_task,
)
from onyx.db.scheduled_task import create_scheduled_task, soft_delete_scheduled_task
from onyx.tools.tool_implementations.web_search.models import WEB_SEARCH_PREFIX
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.db.agent_sharing_helpers import (
    create_test_persona,
)


def _chat(db_session: Session, user: User, *, bot: bool = False) -> ChatSession:
    return create_chat_session(
        db_session,
        description=None,
        user_id=user.id,
        persona_id=DEFAULT_PERSONA_ID,
        onyxbot_flow=bot,
    )


def _send(db_session: Session, chat: ChatSession, message_type: MessageType) -> None:
    root = get_or_create_root_message(chat.id, db_session)
    create_new_chat_message(
        chat_session_id=chat.id,
        parent_message=root,
        message="What is our leave policy?",
        token_count=5,
        message_type=message_type,
        db_session=db_session,
    )


def _cite(
    db_session: Session,
    chat: ChatSession,
    *,
    from_the_web: bool = False,
    document_id: str | None = None,
    cited: bool = True,
) -> None:
    """An answer in ``chat`` that cites one document, or none."""
    document = SearchDoc(
        document_id=document_id or f"doc-{uuid4().hex}",
        chunk_ind=0,
        semantic_id="Handbook",
        link=None,
        blurb="Leave policy",
        boost=0,
        source_type=DocumentSource.WEB if from_the_web else DocumentSource.FILE,
        hidden=False,
        doc_metadata={},
        score=1.0,
        match_highlights=[],
        is_internet=from_the_web,
    )
    db_session.add(document)
    db_session.flush()
    root = get_or_create_root_message(chat.id, db_session)
    answer = create_new_chat_message(
        chat_session_id=chat.id,
        parent_message=root,
        message="Twenty days a year [1].",
        token_count=5,
        message_type=MessageType.ASSISTANT,
        db_session=db_session,
    )
    answer.search_docs = [document]
    answer.citations = {1: document.id} if cited else None
    db_session.commit()


def test_a_sent_question_ticks_until_its_chat_is_deleted(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    user = make_test_user("checklist_question")
    assert not has_asked_question(db_session, user.id)

    chat = _chat(db_session, user)
    assert not has_asked_question(db_session, user.id)

    _send(db_session, chat, MessageType.USER)
    assert has_asked_question(db_session, user.id)

    delete_chat_session(user.id, chat.id, db_session, hard_delete=False)
    assert not has_asked_question(db_session, user.id)


def test_answers_bot_chats_and_other_people_do_not_count(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    user = make_test_user("checklist_question_owner")
    someone_else = make_test_user("checklist_question_other")

    _send(db_session, _chat(db_session, user), MessageType.ASSISTANT)
    _send(db_session, _chat(db_session, user, bot=True), MessageType.USER)
    _send(db_session, _chat(db_session, someone_else), MessageType.USER)

    assert not has_asked_question(db_session, user.id)


def test_a_scheduled_task_run_is_not_a_question(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    user = make_test_user("checklist_question_run")
    task = create_scheduled_task(
        db_session=db_session,
        user_id=user.id,
        name="Friday update",
        prompt="Summarize what the team did this week.",
        rrule="DTSTART:20260101T000000\nRRULE:FREQ=WEEKLY;BYDAY=FR;BYHOUR=9;BYMINUTE=0",
        timezone="UTC",
        editor_mode="advanced",
    )
    chat = _chat(db_session, user)
    db_session.add(
        ScheduledTaskRun(
            task_id=task.id,
            chat_session_id=chat.id,
            trigger_source=ScheduledTaskTriggerSource.MANUAL_RUN_NOW,
        )
    )
    db_session.commit()

    _send(db_session, chat, MessageType.USER)

    assert not has_asked_question(db_session, user.id)


def test_a_published_file_ticks_until_its_chat_is_deleted(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    user = make_test_user("checklist_file")
    chat = _chat(db_session, user)
    assert not has_published_file(db_session, user.id)

    db_session.add(
        ChatArtifact(
            chat_session_id=chat.id,
            user_id=user.id,
            path=f"/outputs/leave-{uuid4().hex[:8]}.pdf",
        )
    )
    db_session.commit()
    assert has_published_file(db_session, user.id)

    delete_chat_session(user.id, chat.id, db_session, hard_delete=False)
    assert not has_published_file(db_session, user.id)


def test_a_scheduled_task_ticks_until_it_is_deleted(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    user = make_test_user("checklist_task")
    assert not has_scheduled_task(db_session, user.id)

    task = create_scheduled_task(
        db_session=db_session,
        user_id=user.id,
        name="Friday update",
        prompt="Summarize what the team did this week.",
        rrule="DTSTART:20260101T000000\nRRULE:FREQ=WEEKLY;BYDAY=FR;BYHOUR=9;BYMINUTE=0",
        timezone="UTC",
        editor_mode="advanced",
    )
    db_session.commit()
    assert has_scheduled_task(db_session, user.id)

    soft_delete_scheduled_task(db_session=db_session, task_id=task.id, user_id=user.id)
    db_session.commit()
    assert not has_scheduled_task(db_session, user.id)


def test_an_agent_someone_made_ticks_the_agent_step(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    create_test_persona(db_session, make_test_user("checklist_agent"))

    assert has_custom_personas(db_session)


def test_an_indexed_connector_ticks_the_source_step(db_session: Session) -> None:
    connector = Connector(
        name=f"checklist-{uuid4().hex[:8]}",
        source=DocumentSource.FILE,
        input_type=InputType.LOAD_STATE,
        connector_specific_config={"file_locations": []},
    )
    credential = Credential(credential_json={}, source=DocumentSource.FILE)
    db_session.add_all([connector, credential])
    db_session.flush()
    pair = ConnectorCredentialPair(
        connector_id=connector.id,
        credential_id=credential.id,
        name=connector.name,
        status=ConnectorCredentialPairStatus.ACTIVE,
        access_type=AccessType.PUBLIC,
    )
    db_session.add(pair)
    db_session.commit()
    try:
        assert has_added_cc_pairs(db_session)
        assert has_first_index_pending_cc_pairs(db_session)

        pair.last_successful_index_time = datetime.now(timezone.utc)
        db_session.commit()
        assert has_indexed_added_cc_pairs(db_session)
    finally:
        for row in (pair, connector, credential):
            db_session.delete(row)
        db_session.commit()


def test_a_federated_source_ticks_the_source_step(db_session: Session) -> None:
    federated = FederatedConnector(
        source=FederatedConnectorSource.FEDERATED_SLACK, credentials={}, config={}
    )
    db_session.add(federated)
    db_session.commit()
    try:
        assert has_federated_connectors(db_session)
    finally:
        db_session.delete(federated)
        db_session.commit()


def test_an_answer_citing_a_workspace_document_counts_until_its_chat_is_deleted(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    user = make_test_user("checklist_cited")
    chat = _chat(db_session, user)
    assert not has_cited_own_document(db_session, user.id)

    _cite(db_session, chat)
    assert has_cited_own_document(db_session, user.id)

    delete_chat_session(user.id, chat.id, db_session, hard_delete=False)
    assert not has_cited_own_document(db_session, user.id)


def test_web_citations_uncited_answers_bots_and_other_people_do_not_count(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    user = make_test_user("checklist_cited_not")
    someone_else = make_test_user("checklist_cited_other")

    _cite(db_session, _chat(db_session, user), from_the_web=True)
    # A page opened from the web by its URL is not marked as internet.
    _cite(
        db_session,
        _chat(db_session, user),
        document_id=f"{WEB_SEARCH_PREFIX}https://example.com/{uuid4().hex}",
    )
    _cite(db_session, _chat(db_session, user), cited=False)
    _cite(db_session, _chat(db_session, user, bot=True))
    _cite(db_session, _chat(db_session, someone_else))

    assert not has_cited_own_document(db_session, user.id)
    assert has_cited_own_document(db_session, someone_else.id)


def test_a_document_id_like_the_web_prefix_still_counts(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    """The web prefix is matched as text, so its underscores match only
    underscores."""
    user = make_test_user("checklist_cited_prefix")

    _cite(
        db_session,
        _chat(db_session, user),
        document_id=f"WEB-SEARCH-DOC-{uuid4().hex}",
    )

    assert has_cited_own_document(db_session, user.id)
