from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, ClassVar

import httpx
from pydantic import BaseModel
from typing_extensions import override

from onyx.access.models import ExternalAccess
from onyx.connectors.exceptions import CredentialExpiredError
from onyx.connectors.interfaces import (
    CheckpointedConnectorWithPermSync,
    CheckpointedSlimConnector,
    CheckpointOutput,
    PermissionRecheckConnector,
    SecondsSinceUnixEpoch,
    SlimCheckpointOutput,
)
from onyx.connectors.models import (
    ConnectorCheckpoint,
    ConnectorFailure,
    Document,
    SlimDocumentStub,
)
from onyx.connectors.personal_index.models import AccessResult, DocumentAccessCheck
from onyx.utils.logger import setup_logger

if TYPE_CHECKING:
    from onyx.connectors.personal_index.token_source import IntegrationTokenSource

logger = setup_logger()


EXTERNAL_USER_EMAILS = {"test@example.com", "admin@example.com"}
EXTERNAL_USER_GROUP_IDS = {"mock-group-1", "mock-group-2"}


class MockConnectorCheckpoint(ConnectorCheckpoint):
    last_document_id: str | None = None


class SingleConnectorYield(BaseModel):
    documents: list[Document]
    checkpoint: MockConnectorCheckpoint
    failures: list[ConnectorFailure]
    unhandled_exception: str | None = None


class MockConnector(
    CheckpointedConnectorWithPermSync[MockConnectorCheckpoint],
    CheckpointedSlimConnector[MockConnectorCheckpoint],
    PermissionRecheckConnector,
):
    """Reads its documents from the mock connector server. With a personal
    index token source, it reads the documents, the slim listing and the
    re-check answers that the test set for the user's token; without one, it
    reads ``/get-documents``."""

    same_content_for_every_reader: ClassVar[bool] = True
    supports_listing_only: ClassVar[bool] = True

    def __init__(
        self,
        mock_server_host: str,
        mock_server_port: int,
    ) -> None:
        self.mock_server_host = mock_server_host
        self.mock_server_port = mock_server_port
        self.client = httpx.Client(timeout=30.0)

        self.connector_yields: list[SingleConnectorYield] | None = None
        self.current_yield_index: int = 0
        self.token_source: IntegrationTokenSource | None = None

    def load_credentials(
        self,
        credentials: dict[str, Any],  # noqa: ARG002
    ) -> dict[str, Any] | None:
        response = self.client.get(self._get_mock_server_url("get-documents"))
        response.raise_for_status()
        self._set_yields(response.json())
        return None

    @override
    def set_integration_token_source(
        self, token_source: "IntegrationTokenSource"
    ) -> None:
        self.token_source = token_source

    def _set_yields(self, data: list[dict[str, Any]]) -> None:
        self.connector_yields = [
            SingleConnectorYield(**yield_data) for yield_data in data
        ]

    def _token(self) -> str:
        if self.token_source is None:
            raise RuntimeError("Bug: the mock connector has no token source.")
        return self.token_source.get_access_token().access_token

    def _personal_index_post(self, endpoint: str, body: dict[str, Any]) -> Any:
        response = self.client.post(
            self._get_mock_server_url(f"personal-index/{endpoint}"), json=body
        )
        if response.status_code == 401:
            raise CredentialExpiredError("The mock source refused the token.")
        response.raise_for_status()
        return response.json()

    def _load_token_yields(self) -> None:
        self._set_yields(
            self._personal_index_post("get-documents", {"token": self._token()})
        )

    def _check_access(self, ids: Sequence[str], kind: str) -> dict[str, AccessResult]:
        data = self._personal_index_post(
            "check-access", {"token": self._token(), "ids": list(ids), "kind": kind}
        )
        return {
            item_id: AccessResult(result) for item_id, result in data["results"].items()
        }

    @override
    def check_document_access(
        self,
        checks: Sequence[DocumentAccessCheck],
        *,
        deadline_monotonic: float | None = None,  # noqa: ARG002
    ) -> dict[str, AccessResult]:
        return self._check_access([check.document_id for check in checks], "document")

    @override
    def check_hierarchy_node_access(
        self,
        raw_node_ids: Sequence[str],
        *,
        deadline_monotonic: float | None = None,  # noqa: ARG002
    ) -> dict[str, AccessResult]:
        return self._check_access(raw_node_ids, "node")

    def _get_mock_server_url(self, endpoint: str) -> str:
        return f"http://{self.mock_server_host}:{self.mock_server_port}/{endpoint}"

    def _save_checkpoint(self, checkpoint: MockConnectorCheckpoint) -> None:
        response = self.client.post(
            self._get_mock_server_url("add-checkpoint"),
            json=checkpoint.model_dump(mode="json"),
        )
        response.raise_for_status()

    def _load_from_checkpoint_common(
        self,
        start: SecondsSinceUnixEpoch,  # noqa: ARG002
        end: SecondsSinceUnixEpoch,  # noqa: ARG002
        checkpoint: MockConnectorCheckpoint,
        include_permissions: bool = False,
    ) -> CheckpointOutput[MockConnectorCheckpoint]:
        if self.connector_yields is None and self.token_source is not None:
            self._load_token_yields()
        if self.connector_yields is None:
            raise ValueError("No connector yields configured")

        self._save_checkpoint(checkpoint)

        yield_index = self.current_yield_index
        self.current_yield_index += 1
        current_yield = self.connector_yields[yield_index]

        if current_yield.unhandled_exception:
            raise RuntimeError(current_yield.unhandled_exception)

        for document in current_yield.documents:
            if include_permissions and document.external_access is None:
                document.external_access = ExternalAccess(
                    external_user_emails=EXTERNAL_USER_EMAILS,
                    external_user_group_ids=EXTERNAL_USER_GROUP_IDS,
                    is_public=False,
                )
            yield document

        for failure in current_yield.failures:
            yield failure

        return current_yield.checkpoint

    def load_from_checkpoint(
        self,
        start: SecondsSinceUnixEpoch,
        end: SecondsSinceUnixEpoch,
        checkpoint: MockConnectorCheckpoint,
    ) -> CheckpointOutput[MockConnectorCheckpoint]:
        return self._load_from_checkpoint_common(
            start, end, checkpoint, include_permissions=False
        )

    @override
    def load_from_checkpoint_with_perm_sync(
        self,
        start: SecondsSinceUnixEpoch,
        end: SecondsSinceUnixEpoch,
        checkpoint: MockConnectorCheckpoint,
    ) -> CheckpointOutput[MockConnectorCheckpoint]:
        return self._load_from_checkpoint_common(
            start, end, checkpoint, include_permissions=True
        )

    @override
    def retrieve_slim_docs_from_checkpoint(
        self,
        start: SecondsSinceUnixEpoch,  # noqa: ARG002
        end: SecondsSinceUnixEpoch,  # noqa: ARG002
        checkpoint: MockConnectorCheckpoint,  # noqa: ARG002
        include_permissions: bool = False,  # noqa: ARG002
    ) -> SlimCheckpointOutput[MockConnectorCheckpoint]:
        """The document IDs that the test listed for the user's token, in one
        call. Stubs, as a listing-only attempt adds rows only for stubs. A
        pair with no token source (the content pair's prune) lists as the
        admin, with the empty token."""
        token = self._token() if self.token_source is not None else ""
        data = self._personal_index_post("list", {"token": token})
        for document_id in data["ids"]:
            yield SlimDocumentStub(id=document_id)
        return MockConnectorCheckpoint(has_more=False)

    @override
    def build_dummy_checkpoint(self) -> MockConnectorCheckpoint:
        return MockConnectorCheckpoint(
            has_more=True,
            last_document_id=None,
        )

    def validate_checkpoint_json(self, checkpoint_json: str) -> MockConnectorCheckpoint:
        return MockConnectorCheckpoint.model_validate_json(checkpoint_json)
