from uuid import uuid4

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from onyx.configs.constants import DocumentSource
from onyx.db.enums import AccessType
from onyx.db.models import ConnectorCredentialPair, DocumentByConnectorCredentialPair
from tests.integration.common_utils.constants import API_SERVER_URL, NUM_DOCS
from tests.integration.common_utils.document_index import DocumentIndexClient
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.api_key import DATestAPIKey
from tests.integration.common_utils.test_models import (
    DATestCCPair,
    DATestUser,
    SimpleTestDocument,
)


def _verify_document_permissions(
    retrieved_doc: dict,
    cc_pair: DATestCCPair,
    doc_creating_user: DATestUser,
    doc_set_names: list[str] | None = None,
    group_names: list[str] | None = None,
) -> None:
    acl_keys = set(retrieved_doc.get("access_control_list") or [])
    print(f"ACL keys: {acl_keys}")

    if cc_pair.access_type == AccessType.PUBLIC:
        if not retrieved_doc.get("public"):
            raise ValueError(
                f"Document {retrieved_doc['document_id']} is public but is not marked public in the index"
            )

    if f"user_email:{doc_creating_user.email}" not in acl_keys:
        raise ValueError(
            f"Document {retrieved_doc['document_id']} was created by user"
            f" {doc_creating_user.email} but does not have the user_email:{doc_creating_user.email} ACL key"
        )

    if group_names is not None:
        expected_group_keys = {f"group:{group_name}" for group_name in group_names}
        found_group_keys = {key for key in acl_keys if key.startswith("group:")}
        if found_group_keys != expected_group_keys:
            raise ValueError(
                f"Document {retrieved_doc['document_id']} has incorrect group ACL keys. "
                f"Expected: {expected_group_keys}  Found: {found_group_keys}\n"
                f"All ACL keys: {acl_keys}"
            )

    if doc_set_names is not None:
        found_doc_set_names = set(retrieved_doc.get("document_sets") or [])
        if found_doc_set_names != set(doc_set_names):
            raise ValueError(
                f"Document set names mismatch. \nFound: {found_doc_set_names}, \nExpected: {set(doc_set_names)}"
            )


def _generate_dummy_document(
    document_id: str,
    cc_pair_id: int,
    content: str | None = None,
    extra_metadata: dict | None = None,
) -> dict:
    text = content or f"This is test document {document_id}"

    metadata: dict = {"document_id": document_id}
    if extra_metadata:
        metadata.update(extra_metadata)

    return {
        "document": {
            "id": document_id,
            "sections": [
                {
                    "text": text,
                    "link": f"{document_id}",
                }
            ],
            "source": DocumentSource.NOT_APPLICABLE,
            "metadata": metadata,
            "semantic_identifier": f"Test Document {document_id}",
            "from_ingestion_api": True,
        },
        "cc_pair_id": cc_pair_id,
    }


class DocumentManager:
    """
    Manager for seeding documents via the ingestion API.
    Used to test various connector features.
    """

    @staticmethod
    def seed_dummy_docs(
        cc_pair: DATestCCPair,
        api_key: DATestAPIKey,
        num_docs: int = NUM_DOCS,
        document_ids: list[str] | None = None,
    ) -> list[SimpleTestDocument]:
        # Use provided document_ids if available, otherwise generate random UUIDs
        if document_ids is None:
            document_ids = [f"test-doc-{uuid4()}" for _ in range(num_docs)]
        else:
            num_docs = len(document_ids)
        documents: list[dict] = []
        for document_id in document_ids:
            document = _generate_dummy_document(document_id, cc_pair.id)
            documents.append(document)
            response = client.post(
                f"{API_SERVER_URL}/onyx-api/ingestion",
                json=document,
                headers=api_key.headers,
            )
            response.raise_for_status()
        DocumentIndexClient().refresh()

        print(
            f"Seeding docs for api_key_id={api_key.api_key_id} completed successfully."
        )
        return [
            SimpleTestDocument(
                id=document["document"]["id"],
                content=document["document"]["sections"][0]["text"],
            )
            for document in documents
        ]

    @staticmethod
    def seed_doc_with_content(
        cc_pair: DATestCCPair,
        content: str,
        api_key: DATestAPIKey,
        document_id: str | None = None,
        metadata: dict | None = None,
    ) -> SimpleTestDocument:
        # Use provided document_ids if available, otherwise generate random UUIDs
        if document_id is None:
            document_id = f"test-doc-{uuid4()}"
        document: dict = _generate_dummy_document(
            document_id,
            cc_pair.id,
            content,
            extra_metadata=metadata,
        )
        response = client.post(
            f"{API_SERVER_URL}/onyx-api/ingestion",
            json=document,
            headers=api_key.headers,
        )
        response.raise_for_status()
        DocumentIndexClient().refresh()

        print(
            f"Seeding doc for api_key_id={api_key.api_key_id} completed successfully."
        )

        return SimpleTestDocument(
            id=document["document"]["id"],
            content=document["document"]["sections"][0]["text"],
        )

    @staticmethod
    def verify(
        document_index_client: DocumentIndexClient,
        cc_pair: DATestCCPair,
        doc_creating_user: DATestUser,
        # If None, will not check doc sets or groups
        # If empty list, will check for empty doc sets or groups
        doc_set_names: list[str] | None = None,
        group_names: list[str] | None = None,
        verify_deleted: bool = False,
    ) -> None:
        doc_ids = [document.id for document in cc_pair.documents]
        retrieved_chunks = document_index_client.get_chunks_by_document_id(doc_ids)

        retrieved_docs = {chunk["document_id"]: chunk for chunk in retrieved_chunks}

        for document in cc_pair.documents:
            retrieved_doc = retrieved_docs.get(document.id)
            if not retrieved_doc:
                if not verify_deleted:
                    print(f"Document not found: {document.id}")
                    print(retrieved_docs.keys())
                    print(retrieved_docs.values())
                    raise ValueError(f"Document not found: {document.id}")
                continue
            if verify_deleted:
                raise ValueError(
                    f"Document found when it should be deleted: {document.id}"
                )
            _verify_document_permissions(
                retrieved_doc,
                cc_pair,
                doc_creating_user,
                doc_set_names,
                group_names,
            )

    @staticmethod
    def fetch_documents_for_cc_pair(
        cc_pair_id: int,
        db_session: Session,
        document_index_client: DocumentIndexClient,
    ) -> list[SimpleTestDocument]:
        stmt = (
            select(DocumentByConnectorCredentialPair)
            .join(
                ConnectorCredentialPair,
                and_(
                    DocumentByConnectorCredentialPair.connector_id
                    == ConnectorCredentialPair.connector_id,
                    DocumentByConnectorCredentialPair.credential_id
                    == ConnectorCredentialPair.credential_id,
                ),
            )
            .where(ConnectorCredentialPair.id == cc_pair_id)
        )
        documents = db_session.execute(stmt).scalars().all()
        if not documents:
            return []

        doc_ids = [document.id for document in documents]
        retrieved_chunks = document_index_client.get_chunks_by_document_id(doc_ids)

        final_docs: list[SimpleTestDocument] = []
        # NOTE: we're assuming that for these tests we only have one chunk per
        # document for now
        for chunk in retrieved_chunks:
            doc_id = chunk["document_id"]
            doc_content = chunk["content"]
            image_file_id = chunk.get("image_file_id")
            final_docs.append(
                SimpleTestDocument(
                    id=doc_id, content=doc_content, image_file_id=image_file_id
                )
            )

        return final_docs


class IngestionManager(DocumentManager):
    """
    Manager for additional ingestion API endpoints not covered by DocumentManager.
    Used specifically to test the ingestion API.
    """

    @staticmethod
    def ingest(
        document_id: str,
        api_key: DATestAPIKey,
        cc_pair_id: int | None = None,
    ) -> dict:
        """Sends one document and returns the response body. Without
        `cc_pair_id`, the request has no such field."""
        body = _generate_dummy_document(document_id, cc_pair_id=0)
        if cc_pair_id is None:
            del body["cc_pair_id"]
        else:
            body["cc_pair_id"] = cc_pair_id
        response = client.post(
            f"{API_SERVER_URL}/onyx-api/ingestion",
            json=body,
            headers=api_key.headers,
        )
        response.raise_for_status()
        return response.json()

    @staticmethod
    def ingest_image(
        document_id: str,
        image_file_id: str,
        cc_pair_id: int,
        user_performing_action: DATestUser,
    ) -> dict:
        """Sends one document whose only section is an uploaded image and
        returns the response body."""
        response = client.post(
            f"{API_SERVER_URL}/onyx-api/ingestion",
            json={
                "document": {
                    "id": document_id,
                    "semantic_identifier": document_id,
                    "metadata": {},
                    "source": DocumentSource.FILE,
                    "sections": [
                        {
                            "image_file_id": image_file_id,
                            "link": f"https://example.com/{document_id}",
                        }
                    ],
                },
                "cc_pair_id": cc_pair_id,
            },
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return response.json()

    @staticmethod
    def list_all_ingestion_docs(
        api_key: DATestAPIKey,
    ) -> list[dict]:
        response = client.get(
            f"{API_SERVER_URL}/onyx-api/ingestion",
            headers=api_key.headers,
        )
        response.raise_for_status()
        return response.json()

    @staticmethod
    def delete(
        document_id: str,
        api_key: DATestAPIKey,
    ) -> None:
        response = client.delete(
            f"{API_SERVER_URL}/onyx-api/ingestion/{document_id}",
            headers=api_key.headers,
        )
        response.raise_for_status()
        DocumentIndexClient().refresh()
        print(f"Deleted document {document_id} successfully.")
