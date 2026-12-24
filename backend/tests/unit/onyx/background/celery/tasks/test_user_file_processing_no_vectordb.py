"""Tests for no-vector-DB user file processing paths.

Verifies that when DISABLE_VECTOR_DB is True:
- process_user_file_impl calls _process_user_file_without_vector_db (not indexing)
- _process_user_file_without_vector_db extracts text, counts tokens, stores plaintext,
  sets status=COMPLETED and chunk_count=0
- delete_user_file_impl skips vector DB chunk deletion
- project_sync_user_file_impl skips vector DB metadata update
"""

from datetime import datetime, timezone
from io import BytesIO
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from onyx.background.celery.tasks.user_file_processing.tasks import (
    _process_user_file_without_vector_db,
    delete_user_file_impl,
    process_user_file_impl,
    project_sync_user_file_impl,
)
from onyx.configs.constants import DocumentSource
from onyx.connectors.models import Document, TextSection
from onyx.db.enums import UserFileStatus
from onyx.db.models import FileRecord

TASKS_MODULE = "onyx.background.celery.tasks.user_file_processing.tasks"
LLM_FACTORY_MODULE = "onyx.llm.factory"


def _make_documents(texts: list[str]) -> list[Document]:
    """Build a list of Document objects with the given section texts."""
    return [
        Document(
            id=str(uuid4()),
            source=DocumentSource.USER_FILE,
            sections=[TextSection(text=t)],
            semantic_identifier=f"test-doc-{i}",
            metadata={},
        )
        for i, t in enumerate(texts)
    ]


def _make_user_file(
    *,
    status: UserFileStatus = UserFileStatus.PROCESSING,
    file_id: str = "test-file-id",
    name: str = "test.txt",
    incognito: bool = False,
) -> MagicMock:
    """Return a MagicMock mimicking a UserFile ORM instance."""
    uf = MagicMock()
    uf.id = uuid4()
    uf.file_id = file_id
    uf.name = name
    uf.status = status
    # Explicit: an attribute left to MagicMock reads as truthy and would send
    # every file down the incognito branch.
    uf.incognito = incognito
    uf.preview_file_id = None
    uf.processing_attempts = 0
    uf.token_count = None
    uf.chunk_count = None
    uf.last_project_sync_at = None
    uf.projects = []
    uf.assistants = []
    uf.needs_project_sync = True
    uf.needs_persona_sync = True
    return uf


def _mock_session(uf: MagicMock, mock_get_session: MagicMock) -> MagicMock:
    """Wire a session mock so db_session.get(...) returns uf."""
    session = MagicMock()
    session.get.return_value = uf
    mock_get_session.return_value.__enter__.return_value = session
    return session


class TestProcessUserFileWithoutVectorDb:
    @patch(f"{TASKS_MODULE}.get_session_with_current_tenant")
    @patch(f"{TASKS_MODULE}.store_user_file_plaintext")
    @patch(f"{LLM_FACTORY_MODULE}.get_llm_tokenizer_encode_func")
    @patch(f"{LLM_FACTORY_MODULE}.get_default_llm")
    def test_extracts_and_combines_text(
        self,
        mock_get_llm: MagicMock,  # noqa: ARG002
        mock_get_encode: MagicMock,
        mock_store_plaintext: MagicMock,
        mock_get_session: MagicMock,
    ) -> None:
        mock_encode = MagicMock(return_value=[1, 2, 3, 4, 5])
        mock_get_encode.return_value = mock_encode

        uf = _make_user_file()
        docs = _make_documents(["hello world", "foo bar"])
        _mock_session(uf, mock_get_session)

        _process_user_file_without_vector_db(user_file_id=uf.id, documents=docs)

        stored_text = mock_store_plaintext.call_args.kwargs["plaintext_content"]
        assert "hello world" in stored_text
        assert "foo bar" in stored_text

    @patch(f"{TASKS_MODULE}.get_session_with_current_tenant")
    @patch(f"{TASKS_MODULE}.store_user_file_plaintext")
    @patch(f"{LLM_FACTORY_MODULE}.get_llm_tokenizer_encode_func")
    @patch(f"{LLM_FACTORY_MODULE}.get_default_llm")
    def test_computes_token_count(
        self,
        mock_get_llm: MagicMock,  # noqa: ARG002
        mock_get_encode: MagicMock,
        mock_store_plaintext: MagicMock,  # noqa: ARG002
        mock_get_session: MagicMock,
    ) -> None:
        mock_encode = MagicMock(return_value=list(range(42)))
        mock_get_encode.return_value = mock_encode

        uf = _make_user_file()
        docs = _make_documents(["some text content"])
        _mock_session(uf, mock_get_session)

        _process_user_file_without_vector_db(user_file_id=uf.id, documents=docs)

        assert uf.token_count == 42

    @patch(f"{TASKS_MODULE}.get_session_with_current_tenant")
    @patch(f"{TASKS_MODULE}.store_user_file_plaintext")
    @patch(f"{LLM_FACTORY_MODULE}.get_llm_tokenizer_encode_func")
    @patch(f"{LLM_FACTORY_MODULE}.get_default_llm")
    def test_token_count_falls_back_to_none_on_error(
        self,
        mock_get_llm: MagicMock,
        mock_get_encode: MagicMock,  # noqa: ARG002
        mock_store_plaintext: MagicMock,  # noqa: ARG002
        mock_get_session: MagicMock,
    ) -> None:
        mock_get_llm.side_effect = RuntimeError("No LLM configured")

        uf = _make_user_file()
        docs = _make_documents(["text"])
        _mock_session(uf, mock_get_session)

        _process_user_file_without_vector_db(user_file_id=uf.id, documents=docs)

        assert uf.token_count is None

    @patch(f"{TASKS_MODULE}.get_session_with_current_tenant")
    @patch(f"{TASKS_MODULE}.store_user_file_plaintext")
    @patch(f"{LLM_FACTORY_MODULE}.get_llm_tokenizer_encode_func")
    @patch(f"{LLM_FACTORY_MODULE}.get_default_llm")
    def test_stores_plaintext(
        self,
        mock_get_llm: MagicMock,  # noqa: ARG002
        mock_get_encode: MagicMock,
        mock_store_plaintext: MagicMock,
        mock_get_session: MagicMock,
    ) -> None:
        mock_get_encode.return_value = MagicMock(return_value=[1])

        uf = _make_user_file()
        docs = _make_documents(["content to store"])
        _mock_session(uf, mock_get_session)

        _process_user_file_without_vector_db(user_file_id=uf.id, documents=docs)

        mock_store_plaintext.assert_called_once_with(
            user_file_id=uf.id,
            plaintext_content="content to store",
        )

    @patch(f"{TASKS_MODULE}.get_session_with_current_tenant")
    @patch(f"{TASKS_MODULE}.store_user_file_plaintext")
    @patch(f"{LLM_FACTORY_MODULE}.get_llm_tokenizer_encode_func")
    @patch(f"{LLM_FACTORY_MODULE}.get_default_llm")
    def test_sets_completed_status_and_zero_chunk_count(
        self,
        mock_get_llm: MagicMock,  # noqa: ARG002
        mock_get_encode: MagicMock,
        mock_store_plaintext: MagicMock,  # noqa: ARG002
        mock_get_session: MagicMock,
    ) -> None:
        mock_get_encode.return_value = MagicMock(return_value=[1])

        uf = _make_user_file()
        docs = _make_documents(["text"])
        session = _mock_session(uf, mock_get_session)

        _process_user_file_without_vector_db(user_file_id=uf.id, documents=docs)

        assert uf.status == UserFileStatus.COMPLETED
        assert uf.chunk_count == 0
        assert uf.last_project_sync_at is not None
        session.add.assert_called_once_with(uf)
        session.commit.assert_called_once()

    @patch(f"{TASKS_MODULE}.get_session_with_current_tenant")
    @patch(f"{TASKS_MODULE}.store_user_file_plaintext")
    @patch(f"{LLM_FACTORY_MODULE}.get_llm_tokenizer_encode_func")
    @patch(f"{LLM_FACTORY_MODULE}.get_default_llm")
    def test_preserves_deleting_status(
        self,
        mock_get_llm: MagicMock,  # noqa: ARG002
        mock_get_encode: MagicMock,
        mock_store_plaintext: MagicMock,  # noqa: ARG002
        mock_get_session: MagicMock,
    ) -> None:
        mock_get_encode.return_value = MagicMock(return_value=[1])

        uf = _make_user_file(status=UserFileStatus.DELETING)
        docs = _make_documents(["text"])
        _mock_session(uf, mock_get_session)

        _process_user_file_without_vector_db(user_file_id=uf.id, documents=docs)

        assert uf.status == UserFileStatus.DELETING
        assert uf.chunk_count == 0


class TestProcessImplBranching:
    @patch(f"{TASKS_MODULE}._process_user_file_without_vector_db")
    @patch(f"{TASKS_MODULE}._process_user_file_with_indexing")
    @patch(f"{TASKS_MODULE}.DISABLE_VECTOR_DB", True)
    @patch(f"{TASKS_MODULE}.get_session_with_current_tenant")
    def test_calls_without_vector_db_when_disabled(
        self,
        mock_get_session: MagicMock,
        mock_with_indexing: MagicMock,
        mock_without_vdb: MagicMock,
    ) -> None:
        uf = _make_user_file()
        session = MagicMock()
        session.get.return_value = uf
        mock_get_session.return_value.__enter__.return_value = session

        connector_mock = MagicMock()
        connector_mock.load_from_state.return_value = [_make_documents(["hello"])]

        with patch(f"{TASKS_MODULE}.LocalFileConnector", return_value=connector_mock):
            process_user_file_impl(
                user_file_id=str(uf.id),
                tenant_id="test-tenant",
                redis_locking=False,
            )

        mock_without_vdb.assert_called_once()
        mock_with_indexing.assert_not_called()

    @patch(f"{TASKS_MODULE}._process_user_file_without_vector_db")
    @patch(f"{TASKS_MODULE}._process_user_file_with_indexing")
    @patch(f"{TASKS_MODULE}.DISABLE_VECTOR_DB", False)
    @patch(f"{TASKS_MODULE}.get_session_with_current_tenant")
    def test_calls_with_indexing_when_vector_db_enabled(
        self,
        mock_get_session: MagicMock,
        mock_with_indexing: MagicMock,
        mock_without_vdb: MagicMock,
    ) -> None:
        uf = _make_user_file()
        session = MagicMock()
        session.get.return_value = uf
        mock_get_session.return_value.__enter__.return_value = session

        connector_mock = MagicMock()
        connector_mock.load_from_state.return_value = [_make_documents(["hello"])]

        with patch(f"{TASKS_MODULE}.LocalFileConnector", return_value=connector_mock):
            process_user_file_impl(
                user_file_id=str(uf.id),
                tenant_id="test-tenant",
                redis_locking=False,
            )

        mock_with_indexing.assert_called_once()
        mock_without_vdb.assert_not_called()

    @patch(f"{TASKS_MODULE}._process_user_file_without_vector_db")
    @patch(f"{TASKS_MODULE}._process_user_file_with_indexing")
    @patch(f"{TASKS_MODULE}.DISABLE_VECTOR_DB", False)
    @patch(f"{TASKS_MODULE}.get_session_with_current_tenant")
    def test_incognito_upload_skips_the_search_index(
        self,
        mock_get_session: MagicMock,
        mock_with_indexing: MagicMock,
        mock_without_vdb: MagicMock,
    ) -> None:
        """An incognito upload is extracted for chat but never indexed, even
        with the vector DB enabled."""
        uf = _make_user_file(incognito=True)
        session = MagicMock()
        session.get.return_value = uf
        mock_get_session.return_value.__enter__.return_value = session

        connector_mock = MagicMock()
        connector_mock.load_from_state.return_value = [_make_documents(["hello"])]

        with patch(f"{TASKS_MODULE}.LocalFileConnector", return_value=connector_mock):
            process_user_file_impl(
                user_file_id=str(uf.id),
                tenant_id="test-tenant",
                redis_locking=False,
            )

        mock_without_vdb.assert_called_once()
        mock_with_indexing.assert_not_called()

    @patch(f"{TASKS_MODULE}.run_indexing_pipeline")
    @patch(f"{TASKS_MODULE}.store_user_file_plaintext")
    @patch(f"{TASKS_MODULE}.DISABLE_VECTOR_DB", True)
    @patch(f"{TASKS_MODULE}.get_session_with_current_tenant")
    def test_indexing_pipeline_not_called_when_disabled(
        self,
        mock_get_session: MagicMock,
        mock_store_plaintext: MagicMock,  # noqa: ARG002
        mock_run_pipeline: MagicMock,
    ) -> None:
        """End-to-end: verify run_indexing_pipeline is never invoked."""
        uf = _make_user_file()
        session = MagicMock()
        session.get.return_value = uf
        mock_get_session.return_value.__enter__.return_value = session

        connector_mock = MagicMock()
        connector_mock.load_from_state.return_value = [_make_documents(["content"])]

        with (
            patch(f"{TASKS_MODULE}.LocalFileConnector", return_value=connector_mock),
            patch(f"{LLM_FACTORY_MODULE}.get_default_llm"),
            patch(
                f"{LLM_FACTORY_MODULE}.get_llm_tokenizer_encode_func",
                return_value=MagicMock(return_value=[1, 2, 3]),
            ),
        ):
            process_user_file_impl(
                user_file_id=str(uf.id),
                tenant_id="test-tenant",
                redis_locking=False,
            )

        mock_run_pipeline.assert_not_called()


@pytest.mark.parametrize("disable_vector_db,incognito", [(True, False), (False, True)])
@pytest.mark.parametrize(
    "file_name,content,expected_text",
    [
        (
            "test.txt",
            b'#ONYX_METADATA={"doc_updated_at":"not-a-date"}\ncontent',
            None,
        ),
        ("test.txt", b'#ONYX_METADATA={"doc_updated_at":123}\ncontent', None),
        ("test.txt", b'#ONYX_METADATA={"doc_updated_at":"2026-01-02"}\n', ""),
        ("test.txt", b"content", "content"),
        ("test.unsupported", b"content", ""),
    ],
)
def test_plaintext_user_file_preserves_embedded_metadata_failures(
    disable_vector_db: bool,
    incognito: bool,
    file_name: str,
    content: bytes,
    expected_text: str | None,
) -> None:
    uf = _make_user_file(name=file_name, incognito=incognito)
    store = MagicMock()
    store.read_file_record.return_value = FileRecord(
        file_id=uf.file_id,
        display_name=file_name,
        file_type="text/plain",
        file_size=len(content),
        created_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
    )
    store.read_file.return_value = BytesIO(content)

    with (
        patch(f"{TASKS_MODULE}.DISABLE_VECTOR_DB", disable_vector_db),
        patch(f"{TASKS_MODULE}.get_session_with_current_tenant") as mock_get_session,
        patch(
            "onyx.connectors.file.connector.get_default_file_store", return_value=store
        ),
        patch(
            "onyx.file_processing.extract_file_text.get_unstructured_api_key",
            return_value=None,
        ),
        patch(f"{LLM_FACTORY_MODULE}.get_default_llm"),
        patch(
            f"{LLM_FACTORY_MODULE}.get_llm_tokenizer_encode_func",
            return_value=lambda text: text.split(),
        ),
        patch(f"{TASKS_MODULE}.store_user_file_plaintext") as mock_store_plaintext,
    ):
        _mock_session(uf, mock_get_session)
        process_user_file_impl(
            user_file_id=str(uf.id),
            tenant_id="test-tenant",
            redis_locking=False,
        )

    if expected_text is None:
        assert uf.status == UserFileStatus.FAILED
        mock_store_plaintext.assert_not_called()
    else:
        assert uf.status == UserFileStatus.COMPLETED
        mock_store_plaintext.assert_called_once_with(
            user_file_id=uf.id,
            plaintext_content=expected_text,
        )


class TestDeleteImplNoVectorDb:
    @patch(f"{TASKS_MODULE}.DISABLE_VECTOR_DB", True)
    @patch(f"{TASKS_MODULE}.get_default_file_store")
    @patch(f"{TASKS_MODULE}.get_session_with_current_tenant")
    def test_skips_vector_db_deletion(
        self,
        mock_get_session: MagicMock,
        mock_get_file_store: MagicMock,
    ) -> None:
        uf = _make_user_file(status=UserFileStatus.DELETING)
        session = MagicMock()
        session.get.return_value = uf
        mock_get_session.return_value.__enter__.return_value = session
        mock_get_file_store.return_value = MagicMock()

        with (
            patch(f"{TASKS_MODULE}.get_default_document_index") as mock_get_index,
            patch(f"{TASKS_MODULE}.get_active_search_settings") as mock_get_ss,
        ):
            delete_user_file_impl(
                user_file_id=str(uf.id),
                tenant_id="test-tenant",
                redis_locking=False,
            )

            mock_get_index.assert_not_called()
            mock_get_ss.assert_not_called()

        session.delete.assert_called_once_with(uf)
        session.commit.assert_called_once()

    @patch(f"{TASKS_MODULE}.DISABLE_VECTOR_DB", True)
    @patch(f"{TASKS_MODULE}.get_default_file_store")
    @patch(f"{TASKS_MODULE}.get_session_with_current_tenant")
    def test_still_deletes_file_store_and_db_record(
        self,
        mock_get_session: MagicMock,
        mock_get_file_store: MagicMock,
    ) -> None:
        uf = _make_user_file(status=UserFileStatus.DELETING)
        session = MagicMock()
        session.get.return_value = uf
        mock_get_session.return_value.__enter__.return_value = session

        file_store = MagicMock()
        mock_get_file_store.return_value = file_store

        delete_user_file_impl(
            user_file_id=str(uf.id),
            tenant_id="test-tenant",
            redis_locking=False,
        )

        assert file_store.delete_file.call_count == 2
        session.delete.assert_called_once_with(uf)
        session.commit.assert_called_once()


class TestProjectSyncImplNoVectorDb:
    @patch(f"{TASKS_MODULE}.DISABLE_VECTOR_DB", True)
    @patch(f"{TASKS_MODULE}.get_session_with_current_tenant")
    def test_skips_vector_db_update(
        self,
        mock_get_session: MagicMock,
    ) -> None:
        uf = _make_user_file(status=UserFileStatus.COMPLETED)
        session = MagicMock()
        session.get.return_value = uf
        mock_get_session.return_value.__enter__.return_value = session

        with (
            patch(
                f"{TASKS_MODULE}.fetch_user_files_with_access_relationships",
                return_value=[uf],
            ),
            patch(f"{TASKS_MODULE}.get_default_document_index") as mock_get_index,
            patch(f"{TASKS_MODULE}.get_active_search_settings") as mock_get_ss,
        ):
            project_sync_user_file_impl(
                user_file_id=str(uf.id),
                tenant_id="test-tenant",
                redis_locking=False,
            )

            mock_get_index.assert_not_called()
            mock_get_ss.assert_not_called()

    @patch(f"{TASKS_MODULE}.DISABLE_VECTOR_DB", True)
    @patch(f"{TASKS_MODULE}.get_session_with_current_tenant")
    def test_still_clears_sync_flags(
        self,
        mock_get_session: MagicMock,
    ) -> None:
        uf = _make_user_file(status=UserFileStatus.COMPLETED)
        session = MagicMock()
        session.get.return_value = uf
        mock_get_session.return_value.__enter__.return_value = session

        with patch(
            f"{TASKS_MODULE}.fetch_user_files_with_access_relationships",
            return_value=[uf],
        ):
            project_sync_user_file_impl(
                user_file_id=str(uf.id),
                tenant_id="test-tenant",
                redis_locking=False,
            )

        assert uf.needs_project_sync is False
        assert uf.needs_persona_sync is False
        assert uf.last_project_sync_at is not None
        session.add.assert_called_once_with(uf)
        session.commit.assert_called_once()
