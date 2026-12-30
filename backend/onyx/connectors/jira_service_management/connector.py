import re
from typing import Any
from urllib.parse import urlparse

from more_itertools import chunked

from onyx.configs.app_configs import INDEX_BATCH_SIZE, JIRA_CONNECTOR_MAX_TICKET_SIZE
from onyx.configs.constants import DocumentSource
from onyx.connectors.credentials_provider import OnyxStaticCredentialsProvider
from onyx.connectors.cross_connector_utils.miscellaneous_utils import time_str_to_utc
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    InsufficientPermissionsError,
)
from onyx.connectors.interfaces import (
    GenerateDocumentsOutput,
    GenerateSlimDocumentOutput,
    LoadConnector,
    SecondsSinceUnixEpoch,
    SlimConnector,
)
from onyx.connectors.jira.source_operations import (
    JIRA_API_TOKEN_KEY,
    JiraApiError,
    JiraSourceOperations,
    service_desk_fetcher,
)
from onyx.connectors.jira.utils import best_effort_basic_expert_info, rich_text
from onyx.connectors.jira_service_management.config import (
    JiraServiceManagementConnectorConfig,
)
from onyx.connectors.jira_service_management.requests import ServiceDeskRequests
from onyx.connectors.models import (
    ConnectorMissingCredentialError,
    Document,
    SlimDocument,
    TextSection,
)
from onyx.indexing.indexing_heartbeat import IndexingHeartbeatInterface

_SOURCE = DocumentSource.JIRA_SERVICE_MANAGEMENT
_PORTAL_ID_RE = re.compile(r"/servicedesk/customer/portal/(\d+)(?:/|$)")


class JiraServiceManagementConnector(LoadConnector, SlimConnector):
    """Index customer requests from one service project, not internal notes."""

    def __init__(
        self,
        jira_base_url: str,
        project_key: str,
        scoped_token: bool = False,
        batch_size: int = INDEX_BATCH_SIZE,
    ) -> None:
        self.config = JiraServiceManagementConnectorConfig(
            jira_base_url=jira_base_url.rstrip("/"),
            project_key=project_key,
            scoped_token=scoped_token,
            batch_size=batch_size,
        )
        self._gateway: JiraSourceOperations | None = None

    def load_credentials(self, credentials: dict[str, Any]) -> None:
        if not credentials.get(JIRA_API_TOKEN_KEY):
            raise ConnectorMissingCredentialError("Jira Service Management")
        self._gateway = JiraSourceOperations(
            credentials_provider=OnyxStaticCredentialsProvider(
                None, _SOURCE.value, credentials
            ),
            connector_specific_config={
                "jira_base_url": self.config.jira_base_url,
                "scoped_token": self.config.scoped_token,
            },
        )

    def _requests(self, *, fast: bool = False) -> ServiceDeskRequests:
        if self._gateway is None:
            raise ConnectorMissingCredentialError("Jira Service Management")
        return ServiceDeskRequests(
            service_desk_fetcher(self._gateway, fast=fast),
            self.config.project_key,
        )

    def validate_connector_settings(self) -> None:
        try:
            requests = self._requests(fast=True)
            ticket = next(requests.tickets(), None)
            if ticket is not None:
                next(requests.public_comments(str(ticket["issueId"])), None)
        except JiraApiError as e:
            if e.status_code == 401:
                raise CredentialExpiredError("Invalid Jira credential (401).") from e
            if e.status_code == 403:
                raise InsufficientPermissionsError(
                    "Service desk access denied (403)."
                ) from e
            raise ConnectorValidationError(str(e)) from e
        except ValueError as e:
            raise ConnectorValidationError(str(e)) from e

    def _url(self, ticket: dict[str, Any]) -> str:
        # Keep portal documents distinct from the Jira connector's /browse/ URLs.
        # serviceDeskId need not equal the portal ID (older projects), so take
        # the portal ID from the request's own portal link. Documents and slim
        # documents both use this, so pruning sees the same IDs.
        web = (ticket.get("_links") or {}).get("web") or ""
        match = _PORTAL_ID_RE.search(urlparse(web).path)
        portal_id = match.group(1) if match else ticket["serviceDeskId"]
        return (
            f"{self.config.jira_base_url}/servicedesk/customer/portal/"
            f"{portal_id}/{ticket['issueKey']}"
        )

    def _document(
        self, ticket: dict[str, Any], requests: ServiceDeskRequests
    ) -> Document:
        url = self._url(ticket)
        key = ticket["issueKey"]
        fields = {
            field["fieldId"]: field.get("value")
            for field in ticket.get("requestFieldValues") or []
        }
        summary = ticket.get("summary") or fields.get("summary") or key
        content = [rich_text(fields.get("description"))]
        for comment in requests.public_comments(str(ticket["issueId"])):
            if body := rich_text(comment.get("body")):
                content.append(f"Comment: {body}")
        text = "\n".join(content).strip() or summary
        text = text.encode("utf-8")[:JIRA_CONNECTOR_MAX_TICKET_SIZE].decode(
            "utf-8", errors="ignore"
        )
        reporter = best_effort_basic_expert_info(ticket.get("reporter"))
        metadata: dict[str, str | list[str]] = {
            "key": key,
            "project": self.config.project_key,
            "service_desk_id": str(ticket["serviceDeskId"]),
        }
        if status := (ticket.get("currentStatus") or {}).get("status"):
            metadata["status"] = status
        if reporter is not None:
            metadata["reporter"] = reporter.get_semantic_name()
        created = (ticket.get("createdDate") or {}).get("iso8601")
        # A status transition is not the last edit. Let Onyx compare content hashes.
        return Document(
            id=url,
            source=_SOURCE,
            sections=[TextSection(link=url, text=text)],
            semantic_identifier=f"{key}: {summary}",
            title=f"{key} {summary}",
            doc_created_at=time_str_to_utc(created) if created else None,
            primary_owners=[reporter] if reporter is not None else None,
            metadata=metadata,
        )

    def load_from_state(self) -> GenerateDocumentsOutput:
        requests = self._requests()
        for batch in chunked(requests.tickets(), self.config.batch_size):
            yield [self._document(ticket, requests) for ticket in batch]

    def retrieve_all_slim_docs(
        self,
        start: SecondsSinceUnixEpoch | None = None,
        end: SecondsSinceUnixEpoch | None = None,
        callback: IndexingHeartbeatInterface | None = None,
    ) -> GenerateSlimDocumentOutput:
        for batch in chunked(self._requests().tickets(), self.config.batch_size):
            if callback is not None:
                if callback.should_stop():
                    raise RuntimeError("Jira Service Management listing cancelled")
                callback.progress("jira_service_management", len(batch))
            yield [SlimDocument(id=self._url(ticket)) for ticket in batch]
