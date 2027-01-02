"""Requests hold no database connection during their slow calls.

Each endpoint below reads what it needs in a short session and closes it
before it calls an LLM, the document index, the file store or a sandbox.
Behind a transaction-mode connection pooler, a session left open (idle in
transaction) across such a call pins a server connection for the whole call.

The tests run the real routes and dependencies against real Postgres and the
configured file store. Only the slow call is replaced or wrapped, and it
records the connections checked out from the pool beyond those open before
the request.
"""

from collections import defaultdict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from io import BytesIO
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, patch
from uuid import uuid4

from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from sqlalchemy.pool import QueuePool

from ee.onyx.search import process_search_query
from ee.onyx.server.query_and_chat import search_backend
from onyx.auth.users import current_user
from onyx.configs.constants import DocumentSource, FileOrigin
from onyx.db.chat import create_chat_session
from onyx.db.engine.sql_engine import SqlEngine
from onyx.db.enums import IncognitoRecordMode, UserFileStatus
from onyx.db.models import User, UserFile
from onyx.file_processing.file_types import PRESENTATION_MIME_TYPE
from onyx.file_store.file_store import get_default_file_store
from onyx.server import usage_limits
from onyx.server.features.persona.api import basic_router as persona_router
from onyx.server.features.skill.api import plugin_router
from onyx.server.features.web_search import api as web_search_api
from onyx.server.query_and_chat import chat_backend
from onyx.skills.ingest import delete_bundle_blob
from onyx.tools.tool_implementations.web_search.models import WebSearchResult
from shared_configs.contextvars import CURRENT_CONTENT_FREE_SESSION_ID_CONTEXTVAR
from shared_configs.enums import WebSearchProviderType
from tests.common.craft.skill_table_isolation import (
    restore_skill_tables,
    snapshot_skill_tables,
)
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.craft.db_helpers import make_chat_custom_skill
from tests.external_dependency_unit.db.agent_sharing_helpers import (
    create_test_persona,
)
from tests.external_dependency_unit.mock_search_pipeline import (
    MockInternalSearchResult,
)


def _connection_counter(db_session: Session) -> Callable[[], int]:
    """The connections checked out beyond those open now. Commits
    `db_session` first, so the test's own session holds none."""
    db_session.commit()
    pool = cast(QueuePool, SqlEngine.get_engine().pool)
    baseline = pool.checkedout()
    return lambda: pool.checkedout() - baseline


def _client(router: APIRouter, user: User) -> TestClient:
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[current_user] = lambda: user
    return TestClient(app)


@contextmanager
def _recorded_file_reads(held: Callable[[], int]) -> Iterator[list[int]]:
    """Wraps the file store read: each read records the connections held
    when it starts, then reads the file."""
    store = get_default_file_store()
    read_file = store.read_file
    reads: list[int] = []

    def recording_read(*args: Any, **kwargs: Any) -> Any:
        reads.append(held())
        return read_file(*args, **kwargs)

    with patch.object(store, "read_file", side_effect=recording_read):
        yield reads


def _upload(db_session: Session, user: User, name: str, mime_type: str) -> UserFile:
    file_id = get_default_file_store().save_file(
        content=BytesIO(b"file content"),
        display_name=name,
        file_origin=FileOrigin.USER_FILE,
        file_type=mime_type,
    )
    user_file = UserFile(
        id=uuid4(),
        user_id=user.id,
        file_id=file_id,
        name=name,
        file_type=mime_type,
        status=UserFileStatus.COMPLETED,
    )
    db_session.add(user_file)
    db_session.commit()
    return user_file


def test_search_ui_holds_no_connection_during_llm_and_index_calls(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    user = make_test_user("search_ui_connection")
    # A user file has no pair rows by design, so the personal index re-check
    # keeps it without a pair row in Postgres.
    chunk = MockInternalSearchResult(
        document_id="connection-doc",
        source_type=DocumentSource.USER_FILE,
        semantic_identifier="Connection doc",
        chunk_ind=0,
        content="text",
    ).to_inference_chunk()
    llm = MagicMock()
    llm.config.api_key = "test-key"
    held = _connection_counter(db_session)
    during: dict[str, list[int]] = defaultdict(list)

    def expand_keywords(**_kwargs: Any) -> list[str]:
        during["expansion"].append(held())
        return ["keyword"]

    def keyword_retrieval(**_kwargs: Any) -> list[Any]:
        during["index"].append(held())
        return [chunk]

    def select_sections(**kwargs: Any) -> tuple[list[Any], None]:
        during["selection"].append(held())
        return kwargs["sections"][:1], None

    index = MagicMock()
    index.keyword_retrieval.side_effect = keyword_retrieval
    with (
        patch.multiple(
            process_search_query,
            expand_keywords=MagicMock(side_effect=expand_keywords),
            get_default_document_index=MagicMock(return_value=index),
            select_sections_for_expansion=MagicMock(side_effect=select_sections),
        ),
        patch.multiple(
            search_backend,
            get_default_llm=MagicMock(return_value=llm),
            get_search_selection_llm=MagicMock(return_value=llm),
        ),
        patch.object(
            process_search_query.EmbeddingModel, "from_db_model"
        ) as build_embedding_model,
    ):
        response = _client(search_backend.router, user).post(
            "/search/send-search-message",
            json={
                "search_query": "connection query",
                "run_query_expansion": True,
                "num_docs_fed_to_llm_selection": 1,
                "hybrid_alpha": 0.0,
            },
        )

    assert response.status_code == 200
    assert response.json()["llm_selected_doc_ids"] == [chunk.document_id]
    assert during == {"expansion": [0], "index": [0, 0], "selection": [0]}
    # A keyword-only search embeds nothing.
    build_embedding_model.assert_not_called()


def test_search_flow_classification_holds_no_connection_during_llm_call(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    user = make_test_user("search_flow_connection")
    llm = MagicMock()
    llm.config.api_key = "test-key"
    held = _connection_counter(db_session)
    during: list[int] = []

    def classify(**_kwargs: Any) -> bool:
        during.append(held())
        return True

    with (
        patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
        patch.object(usage_limits, "_ONYX_MANAGED_API_KEYS", {llm.config.api_key}),
        patch.object(usage_limits, "get_limit_for_usage_type", return_value=10**9),
        patch.multiple(
            search_backend,
            get_default_llm=MagicMock(return_value=llm),
            classify_is_search_flow=MagicMock(side_effect=classify),
        ),
    ):
        response = _client(search_backend.router, user).post(
            "/search/search-flow-classification",
            json={"user_query": "connection query"},
        )

    assert response.status_code == 200
    assert response.json() == {"is_search_flow": True}
    assert during == [0]


def test_web_search_holds_no_connection_during_provider_calls(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    user = make_test_user("web_search_connection")
    held = _connection_counter(db_session)
    during: dict[str, list[int]] = defaultdict(list)

    def read_search_provider(session: Session) -> tuple[Any, Any]:
        session.execute(text("SELECT 1"))
        return SimpleNamespace(provider_type=WebSearchProviderType.EXA), provider

    def read_content_provider(session: Session) -> tuple[None, Any]:
        session.execute(text("SELECT 1"))
        return None, provider

    def search(_query: str) -> list[WebSearchResult]:
        during["search"].append(held())
        return [WebSearchResult(title="Page", link="https://example.com", snippet="a")]

    def contents(_urls: Any) -> list[Any]:
        during["contents"].append(held())
        return []

    provider = MagicMock()
    provider.search.side_effect = search
    provider.contents.side_effect = contents
    with patch.multiple(
        web_search_api,
        _get_active_search_provider=read_search_provider,
        _get_active_content_provider=read_content_provider,
    ):
        response = _client(web_search_api.router, user).post(
            "/web-search/search", json={"queries": ["connection query"]}
        )

    assert response.status_code == 200, response.text
    assert during == {"search": [0], "contents": [0]}


def test_chat_file_download_holds_no_connection_during_file_read(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    user = make_test_user("chat_file_connection")
    upload = _upload(db_session, user, "notes.txt", "text/plain")
    try:
        held = _connection_counter(db_session)
        with _recorded_file_reads(held) as reads:
            response = _client(chat_backend.router, user).get(
                f"/chat/file/{upload.file_id}"
            )

        assert response.status_code == 200
        assert response.content == b"file content"
        assert reads == [0]
    finally:
        get_default_file_store().delete_file(upload.file_id)


def test_skill_file_read_holds_no_connection_during_file_read(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    user = make_test_user("skill_file_connection")
    snapshot = snapshot_skill_tables(db_session)
    _, plugin, bundle_file_id = make_chat_custom_skill(
        db_session,
        user,
        {
            "SKILL.md": "---\nname: connection-notes\ndescription: Notes.\n---\n",
            "notes.md": "the notes",
        },
    )
    try:
        held = _connection_counter(db_session)
        with _recorded_file_reads(held) as reads:
            response = _client(plugin_router, user).get(
                f"/plugins/{plugin.id}/file", params={"path": "notes.md"}
            )

        assert response.status_code == 200
        assert response.json() == {"text": "the notes"}
        assert reads == [0]
    finally:
        db_session.rollback()
        restore_skill_tables(db_session, snapshot)
        delete_bundle_blob(get_default_file_store(), bundle_file_id)


def test_chat_file_preview_holds_no_connection_during_render_and_reads(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    user = make_test_user("chat_preview_connection")
    upload = _upload(db_session, user, "deck.pptx", PRESENTATION_MIME_TYPE)
    pdf = b"%PDF-1.7 preview"
    try:
        held = _connection_counter(db_session)
        renders: list[int] = []

        def render_preview(*_args: Any, **_kwargs: Any) -> SimpleNamespace:
            renders.append(held())
            return SimpleNamespace(pdf=pdf)

        sandbox = MagicMock()
        sandbox.render_preview.side_effect = render_preview
        client = _client(chat_backend.router, user)
        with (
            patch("onyx.chat.file_preview.get_harness_sandbox", return_value=sandbox),
            _recorded_file_reads(held) as reads,
        ):
            made = client.post(f"/chat/file/{upload.file_id}/preview")
            stored = client.get(f"/chat/file/{upload.file_id}?preview=pdf")

        assert made.status_code == 200
        assert made.content == pdf
        assert stored.status_code == 200
        assert stored.content == pdf
        assert renders == [0]
        assert reads == [0, 0]
    finally:
        db_session.refresh(upload)
        for file_id in (upload.file_id, upload.preview_file_id):
            if file_id is not None:
                get_default_file_store().delete_file(file_id)


def test_persona_avatar_holds_no_connection_during_file_read(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    user = make_test_user("avatar_connection")
    persona = create_test_persona(db_session, owner=user)
    file_id = get_default_file_store().save_file(
        content=BytesIO(b"avatar"),
        display_name="avatar.png",
        file_origin=FileOrigin.CHAT_UPLOAD,
        file_type="image/png",
    )
    persona.uploaded_image_id = file_id
    try:
        held = _connection_counter(db_session)
        with _recorded_file_reads(held) as reads:
            response = _client(persona_router, user).get(
                f"/persona/{persona.id}/avatar"
            )

        assert response.status_code == 200
        assert response.content == b"avatar"
        assert reads == [0]
    finally:
        persona.uploaded_image_id = None
        db_session.commit()
        get_default_file_store().delete_file(file_id)


def test_incognito_chat_delete_holds_no_connection_during_file_deletes(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    user = make_test_user("incognito_delete_connection")
    chat = create_chat_session(
        db_session,
        description=None,
        user_id=user.id,
        persona_id=None,
        incognito_record_mode=IncognitoRecordMode.USAGE_ONLY,
    )
    store = get_default_file_store()
    token = CURRENT_CONTENT_FREE_SESSION_ID_CONTEXTVAR.set(str(chat.id))
    try:
        file_id = store.save_file(
            content=BytesIO(b"generated"),
            display_name="chart.png",
            file_origin=FileOrigin.CHAT_IMAGE_GEN,
            file_type="image/png",
        )
    finally:
        CURRENT_CONTENT_FREE_SESSION_ID_CONTEXTVAR.reset(token)
    held = _connection_counter(db_session)
    delete_file = store.delete_file
    deletes: list[int] = []

    def recording_delete(deleted_id: str, *args: Any, **kwargs: Any) -> None:
        if deleted_id == file_id:
            deletes.append(held())
        delete_file(deleted_id, *args, **kwargs)

    with patch.object(store, "delete_file", side_effect=recording_delete):
        response = _client(chat_backend.router, user).delete(
            f"/chat/delete-chat-session/{chat.id}"
        )

    assert response.status_code == 200
    assert deletes == [0]
