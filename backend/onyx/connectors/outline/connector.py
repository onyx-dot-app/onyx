import html
import time
from collections.abc import Callable, Iterator
from typing import Any

from onyx.configs.app_configs import INDEX_BATCH_SIZE
from onyx.configs.constants import DocumentSource
from onyx.connectors.cross_connector_utils.miscellaneous_utils import time_str_to_utc
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    InsufficientPermissionsError,
)
from onyx.connectors.interfaces import (
    GenerateDocumentsOutput,
    LoadConnector,
    PollConnector,
    SecondsSinceUnixEpoch,
)
from onyx.connectors.models import (
    ConnectorMissingCredentialError,
    Document,
    HierarchyNode,
    TextSection,
)
from onyx.connectors.outline.client import (
    OutlineApiClient,
    OutlineClientRequestFailedError,
)


class OutlineConnector(LoadConnector, PollConnector):
    """Connector for Outline knowledge base. Handles authentication, document loading and polling.
    Implements both LoadConnector for initial state loading and PollConnector for incremental updates.
    """

    def __init__(
        self,
        collections: list[str] | None = None,
        batch_size: int = INDEX_BATCH_SIZE,
    ) -> None:
        normalized_collections = (
            [c.strip() for c in collections if c.strip()] if collections else []
        )
        self.collections: list[str] | None = normalized_collections or None
        self.batch_size = batch_size
        self.outline_client: OutlineApiClient | None = None

    def load_credentials(self, credentials: dict[str, Any]) -> dict[str, Any] | None:
        required_keys = ["outline_api_token", "outline_base_url"]
        for key in required_keys:
            if key not in credentials:
                raise ConnectorMissingCredentialError("Outline")

        self.outline_client = OutlineApiClient(
            api_token=credentials["outline_api_token"],
            base_url=credentials["outline_base_url"],
        )
        return None

    @staticmethod
    def _collection_to_document(
        outline_client: OutlineApiClient, collection: dict[str, Any]
    ) -> Document:
        url = outline_client.build_app_url(f"/collection/{collection.get('id')}")
        title = str(collection.get("name", ""))
        name = collection.get("name") or ""
        description = collection.get("description") or ""
        text = name + "\n" + description
        updated_at_str = (
            str(collection.get("updatedAt"))
            if collection.get("updatedAt") is not None
            else None
        )
        created_at_str = (
            str(collection.get("createdAt"))
            if collection.get("createdAt") is not None
            else None
        )
        return Document(
            id="outline_collection__" + str(collection.get("id")),
            sections=[TextSection(link=url, text=html.unescape(text))],
            source=DocumentSource.OUTLINE,
            semantic_identifier="Collection: " + title,
            title=title,
            doc_updated_at=(
                time_str_to_utc(updated_at_str) if updated_at_str is not None else None
            ),
            doc_created_at=(
                time_str_to_utc(created_at_str) if created_at_str is not None else None
            ),
            metadata={"type": "collection"},
        )

    @staticmethod
    def _document_to_document(
        outline_client: OutlineApiClient, document: dict[str, Any]
    ) -> Document:
        url = outline_client.build_app_url(f"/doc/{document.get('id')}")
        title = str(document.get("title", ""))
        doc_title = document.get("title") or ""
        doc_text = document.get("text") or ""
        text = doc_title + "\n" + doc_text
        updated_at_str = (
            str(document.get("updatedAt"))
            if document.get("updatedAt") is not None
            else None
        )
        created_at_str = (
            str(document.get("createdAt"))
            if document.get("createdAt") is not None
            else None
        )
        return Document(
            id="outline_document__" + str(document.get("id")),
            sections=[TextSection(link=url, text=html.unescape(text))],
            source=DocumentSource.OUTLINE,
            semantic_identifier="Document: " + title,
            title=title,
            doc_updated_at=(
                time_str_to_utc(updated_at_str) if updated_at_str is not None else None
            ),
            doc_created_at=(
                time_str_to_utc(created_at_str) if created_at_str is not None else None
            ),
            metadata={"type": "document"},
        )

    def load_from_state(self) -> GenerateDocumentsOutput:
        if self.outline_client is None:
            raise ConnectorMissingCredentialError("Outline")

        return self._fetch_documents()

    def poll_source(
        self, start: SecondsSinceUnixEpoch, end: SecondsSinceUnixEpoch
    ) -> GenerateDocumentsOutput:
        if self.outline_client is None:
            raise ConnectorMissingCredentialError("Outline")

        # Outline API does not support date-based filtering natively,
        # so we implement client-side filtering after fetching documents
        def time_filter(doc: Document) -> bool:
            if doc.doc_updated_at is None:
                return False
            doc_timestamp = doc.doc_updated_at.timestamp()
            if doc_timestamp < start:
                return False
            if doc_timestamp > end:
                return False
            return True

        return self._fetch_documents(time_filter)

    def _iter_endpoint_batches(
        self,
        endpoint: str,
        extra_data: dict[str, Any] | None = None,
    ) -> Iterator[list[dict[str, Any]]]:
        if self.outline_client is None:
            raise ConnectorMissingCredentialError("Outline")

        start_ind = 0
        while True:
            data: dict[str, Any] = {
                "limit": self.batch_size,
                "offset": start_ind,
            }
            if extra_data:
                data.update(extra_data)

            batch = self.outline_client.post(endpoint, data=data).get("data", [])
            if batch:
                yield batch

            num_results = len(batch)
            start_ind += num_results
            if num_results < self.batch_size:
                break
            time.sleep(0.2)

    def _matches_configured_collection(self, collection: dict[str, Any]) -> bool:
        if not self.collections:
            return True

        wanted_lower = {entry.lower() for entry in self.collections}
        collection_id = str(collection.get("id") or "").strip().lower()
        collection_name = str(collection.get("name") or "").strip().lower()
        return collection_id in wanted_lower or collection_name in wanted_lower

    def _yield_filtered_docs(
        self,
        items: list[dict[str, Any]],
        transformer: Callable[[OutlineApiClient, dict[str, Any]], Document],
        time_filter: Callable[[Document], bool] | None,
    ) -> list[Document | HierarchyNode]:
        if self.outline_client is None:
            raise ConnectorMissingCredentialError("Outline")

        docs: list[Document | HierarchyNode] = []
        for item in items:
            doc = transformer(self.outline_client, item)
            if time_filter is None or time_filter(doc):
                docs.append(doc)
        return docs

    def _fetch_documents(
        self, time_filter: Callable[[Document], bool] | None = None
    ) -> GenerateDocumentsOutput:
        if self.outline_client is None:
            raise ConnectorMissingCredentialError("Outline")

        if not self.collections:
            transform_by_endpoint: dict[
                str, Callable[[OutlineApiClient, dict[str, Any]], Document]
            ] = {
                "documents.list": self._document_to_document,
                "collections.list": self._collection_to_document,
            }

            for endpoint, transform in transform_by_endpoint.items():
                for batch in self._iter_endpoint_batches(endpoint):
                    filtered_batch = self._yield_filtered_docs(
                        batch, transform, time_filter
                    )
                    if filtered_batch:
                        yield filtered_batch
            return

        matching_collection_ids: list[str] = []
        seen_collection_ids: set[str] = set()

        for batch in self._iter_endpoint_batches("collections.list"):
            matched_collections = [
                collection
                for collection in batch
                if self._matches_configured_collection(collection)
            ]
            for collection in matched_collections:
                collection_id = collection.get("id")
                if (
                    isinstance(collection_id, str)
                    and collection_id
                    and collection_id not in seen_collection_ids
                ):
                    seen_collection_ids.add(collection_id)
                    matching_collection_ids.append(collection_id)

            filtered_batch = self._yield_filtered_docs(
                matched_collections, self._collection_to_document, time_filter
            )
            if filtered_batch:
                yield filtered_batch

        for collection_id in matching_collection_ids:
            for batch in self._iter_endpoint_batches(
                "documents.list", extra_data={"collectionId": collection_id}
            ):
                matched_docs = [
                    doc
                    for doc in batch
                    if doc.get("collectionId") in seen_collection_ids
                ]
                filtered_batch = self._yield_filtered_docs(
                    matched_docs, self._document_to_document, time_filter
                )
                if filtered_batch:
                    yield filtered_batch

    def validate_connector_settings(self) -> None:
        """
        Validate that the Outline credentials and connector settings are correct.
        Specifically checks that we can make an authenticated request to Outline.
        """
        if not self.outline_client:
            raise ConnectorMissingCredentialError("Outline")

        try:
            _ = self.outline_client.post("auth.info", data={})

        except OutlineClientRequestFailedError as e:
            if e.status_code == 401:
                raise CredentialExpiredError(
                    "Your Outline credentials appear to be invalid or expired (HTTP 401)."
                ) from e
            elif e.status_code == 403:
                raise InsufficientPermissionsError(
                    "The configured Outline token does not have sufficient permissions (HTTP 403)."
                ) from e
            else:
                raise ConnectorValidationError(
                    f"Unexpected Outline error (status={e.status_code}): {e}"
                ) from e

        except Exception as exc:
            raise ConnectorValidationError(
                f"Unexpected error while validating Outline connector settings: {exc}"
            ) from exc
