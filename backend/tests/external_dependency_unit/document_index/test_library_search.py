"""Library search ACL: the chunk of a Library file holds its owner's email
only, so only the owner finds it.

Uses real Postgres and OpenSearch.
"""

from collections.abc import Generator
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete
from sqlalchemy.orm import Session

from onyx.access.access import censor_chunks_for_user
from onyx.access.models import DocumentAccess
from onyx.configs.constants import DocumentSource
from onyx.context.search.models import BaseFilters, IndexFilters, InferenceChunk
from onyx.context.search.preprocessing.access_filters import (
    build_access_filters_for_user,
)
from onyx.db.library_roots import get_or_create_my_files_root
from onyx.db.models import ChatArtifact, LibraryFolder, User
from onyx.document_index.opensearch.client import OpenSearchIndexClient
from onyx.document_index.opensearch.opensearch_document_index import (
    OpenSearchDocumentIndex,
)
from onyx.server.query_and_chat import query_backend
from onyx.server.query_and_chat.models import AdminSearchRequest
from onyx.utils.variable_functionality import (
    fetch_versioned_implementation,
    global_version,
)
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.document_index.conftest import (
    make_chunk,
    make_indexing_metadata,
)

_CONTENT = "quarterly library search report"


class _LibraryFile(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    owner: User
    root_id: UUID
    folder_id: UUID
    file_id: UUID
    doc_id: str


@pytest.fixture(params=[False, True], ids=["ce", "ee"])
def edition(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Generator[None, None, None]:
    is_ee: bool = request.param
    fetch_versioned_implementation.cache_clear()
    monkeypatch.setattr(global_version, "is_ee_version", lambda: is_ee)
    yield
    fetch_versioned_implementation.cache_clear()


@pytest.fixture
def library_file(
    db_session: Session,
    make_test_user: MakeTestUser,
    opensearch_index: OpenSearchDocumentIndex,
    test_index_name: str,
) -> Generator[_LibraryFile, None, None]:
    """A file in a folder of the owner's My files, indexed once."""
    owner = make_test_user("library_search_owner")
    root = get_or_create_my_files_root(db_session, owner.id)
    root_id = root.id
    folder_id = uuid4()
    file_id = uuid4()
    db_session.add(
        LibraryFolder(
            id=folder_id,
            root_id=root_id,
            parent_id=root_id,
            ancestor_ids=[root_id],
            name="Reports",
            created_by_user_id=owner.id,
        )
    )
    db_session.flush()
    db_session.add(
        ChatArtifact(
            id=file_id,
            folder_id=folder_id,
            root_id=root_id,
            ancestor_ids=[root_id, folder_id],
            name="report.md",
        )
    )
    db_session.commit()

    # Indexing writes the file id as the document id.
    doc_id = str(file_id)
    # As the indexing adapter writes it: the owner's email only.
    access = DocumentAccess.build(
        user_emails=[owner.email],
        user_groups=[],
        external_user_emails=[],
        external_user_group_ids=[],
        is_public=False,
    )
    chunk = make_chunk(doc_id, content=_CONTENT)
    chunk = chunk.model_copy(
        update={
            "access": access,
            "source_document": chunk.source_document.model_copy(
                update={"source": DocumentSource.CHAT_ARTIFACT}
            ),
        }
    )
    opensearch_index.index(
        chunks=[chunk], indexing_metadata=make_indexing_metadata([doc_id], [0], [1])
    )
    OpenSearchIndexClient(index_name=test_index_name).refresh_index()
    try:
        yield _LibraryFile(
            owner=owner,
            root_id=root_id,
            folder_id=folder_id,
            file_id=file_id,
            doc_id=doc_id,
        )
    finally:
        opensearch_index.delete(doc_id)
        db_session.rollback()
        db_session.execute(delete(ChatArtifact).where(ChatArtifact.id == file_id))
        # The subfolder cascades; the root blocks the user delete.
        db_session.execute(delete(LibraryFolder).where(LibraryFolder.id == root_id))
        db_session.commit()


def _finds(
    db_session: Session, index: OpenSearchDocumentIndex, user: User, doc_id: str
) -> bool:
    chunks = _retrieve(db_session, index, user)
    return doc_id in {chunk.document_id for chunk in chunks}


def _retrieve(
    db_session: Session, index: OpenSearchDocumentIndex, user: User
) -> list[InferenceChunk]:
    with patch(
        "onyx.context.search.preprocessing.access_filters._build_cc_pair_access_filter",
        return_value=None,
    ):
        access_filters = build_access_filters_for_user(user, db_session)
    return index.keyword_retrieval(
        query=_CONTENT,
        filters=IndexFilters(access_control_list=access_filters.access_control_list),
        num_to_retrieve=100,
    )


@pytest.mark.usefixtures("edition")
def test_only_the_owner_finds_a_library_file(
    db_session: Session,
    make_test_user: MakeTestUser,
    opensearch_index: OpenSearchDocumentIndex,
    library_file: _LibraryFile,
) -> None:
    other = make_test_user("library_search_other")
    doc_id = library_file.doc_id

    assert _finds(db_session, opensearch_index, library_file.owner, doc_id)
    assert not _finds(db_session, opensearch_index, other, doc_id)
    assert doc_id in _admin_search_hits(
        db_session, opensearch_index, library_file.owner
    )
    assert doc_id not in _admin_search_hits(db_session, opensearch_index, other)


def _admin_search_hits(
    db_session: Session, index: OpenSearchDocumentIndex, user: User
) -> set[str]:
    with (
        patch(
            "onyx.context.search.preprocessing.access_filters._build_cc_pair_access_filter",
            return_value=None,
        ),
        patch.object(query_backend, "get_current_search_settings"),
        patch.object(query_backend, "get_default_document_index", return_value=index),
    ):
        response = query_backend.admin_search(
            AdminSearchRequest(query=_CONTENT, filters=BaseFilters()),
            user=user,
            db_session=db_session,
        )
    return {doc.document_id for doc in response.documents}


@pytest.mark.usefixtures("edition")
def test_search_off_hides_before_reindex(
    db_session: Session,
    opensearch_index: OpenSearchDocumentIndex,
    library_file: _LibraryFile,
) -> None:
    owner = library_file.owner
    doc_id = library_file.doc_id

    def censored_hits() -> set[str]:
        chunks = _retrieve(db_session, opensearch_index, owner)
        return {chunk.document_id for chunk in censor_chunks_for_user(chunks, owner)}

    assert doc_id in censored_hits()
    assert doc_id in _admin_search_hits(db_session, opensearch_index, owner)

    # The index delete never runs, so the chunk stays in the index.
    with patch("onyx.indexing.chat_artifact_index.delete_chat_artifacts_from_index"):
        artifact = db_session.get(ChatArtifact, library_file.file_id)
        if artifact is None:
            raise RuntimeError("fixture file is missing")
        artifact.searchable = False
        db_session.commit()

    assert _finds(db_session, opensearch_index, owner, doc_id)
    assert doc_id not in censored_hits()
    assert doc_id not in _admin_search_hits(db_session, opensearch_index, owner)
