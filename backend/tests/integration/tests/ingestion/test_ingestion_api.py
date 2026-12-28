from onyx.configs.constants import DocumentSource
from onyx.connectors.models import InputType
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import Document
from onyx.server.onyx_api.ingestion import MISSING_CC_PAIR_ID_WARNING
from tests.integration.common_utils.document_index import DocumentIndexClient
from tests.integration.common_utils.managers.api_key import APIKeyManager
from tests.integration.common_utils.managers.cc_pair import CCPairManager
from tests.integration.common_utils.managers.document import IngestionManager
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.test_models import DATestUser


def test_ingestion_api_crud(
    reset: None,  # noqa: ARG001
    document_index_client: DocumentIndexClient,
) -> None:
    """Test create, list, and delete via the ingestion API."""
    admin_user: DATestUser = UserManager.create(email="admin@onyx.app")
    cc_pair = CCPairManager.create_from_scratch(
        name="Ingestion-API-Test",
        source=DocumentSource.FILE,
        input_type=InputType.LOAD_STATE,
        connector_specific_config={
            "file_locations": [],
            "file_names": [],
            "zip_metadata_file_id": None,
        },
        user_performing_action=admin_user,
    )
    api_key = APIKeyManager.create(user_performing_action=admin_user)
    api_key.headers.update(admin_user.headers)

    doc = IngestionManager.seed_doc_with_content(
        cc_pair=cc_pair,
        content="Test document",
        document_id="test-doc-1",
        api_key=api_key,
    )

    with get_session_with_current_tenant() as db_session:
        doc_db = db_session.query(Document).filter(Document.id == doc.id).first()
        assert doc_db is not None
        assert doc_db.from_ingestion_api is True

    chunks = document_index_client.get_chunks_by_document_id([doc.id])
    assert len(chunks) == 1

    docs_list = IngestionManager.list_all_ingestion_docs(api_key=api_key)
    assert any(d["document_id"] == doc.id for d in docs_list)

    # DELETE
    IngestionManager.delete(document_id=doc.id, api_key=api_key)

    with get_session_with_current_tenant() as db_session:
        doc_db = db_session.query(Document).filter(Document.id == doc.id).first()
        assert doc_db is None

    chunks = document_index_client.get_chunks_by_document_id([doc.id])
    assert len(chunks) == 0


def test_ingestion_without_cc_pair_id_returns_a_warning(
    reset: None,  # noqa: ARG001
) -> None:
    """A request without cc_pair_id writes to the default pair, which is
    public. The response says so. A request with cc_pair_id has no warning."""
    admin_user: DATestUser = UserManager.create(email="admin@onyx.app")
    cc_pair = CCPairManager.create_from_scratch(
        name="Ingestion-API-Warning-Test",
        source=DocumentSource.FILE,
        input_type=InputType.LOAD_STATE,
        connector_specific_config={
            "file_locations": [],
            "file_names": [],
            "zip_metadata_file_id": None,
        },
        user_performing_action=admin_user,
    )
    api_key = APIKeyManager.create(user_performing_action=admin_user)
    api_key.headers.update(admin_user.headers)

    without_pair = IngestionManager.ingest("test-doc-default-pair", api_key)
    assert without_pair["warnings"] == [MISSING_CC_PAIR_ID_WARNING]

    with_pair = IngestionManager.ingest(
        "test-doc-own-pair", api_key, cc_pair_id=cc_pair.id
    )
    assert with_pair["warnings"] == []
