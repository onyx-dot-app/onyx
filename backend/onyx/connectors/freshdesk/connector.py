import json
from collections.abc import Iterator
from datetime import datetime, timezone
from typing import List

import requests

from onyx.configs.app_configs import INDEX_BATCH_SIZE, REQUEST_TIMEOUT_SECONDS
from onyx.configs.constants import DocumentSource
from onyx.connectors.cross_connector_utils.rate_limit_wrapper import (
    wrap_request_to_handle_ratelimiting,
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
from onyx.connectors.outbound_http import connector_http_session
from onyx.file_processing.html_utils import parse_html_page_basic
from onyx.utils.logger import setup_logger
from onyx.utils.retry_wrapper import retry_builder

logger = setup_logger()

_FRESHDESK_ID_PREFIX = "FRESHDESK_"

# Freshdesk's /api/v2/tickets endpoint hard-caps pagination at 300 pages and
# returns 400 for page >= 301. To get past this on accounts with more than
# (per_page * 300) matching tickets, we roll the ``updated_since`` window
# forward to the last ticket's ``updated_at`` and restart from page 1.
# Source: https://developers.freshdesk.com/api/#list_all_tickets
_FRESHDESK_MAX_PAGE = 300
# 100 is the per_page maximum allowed by the API; using it minimizes the
# number of pages and the number of window rolls.
_FRESHDESK_PER_PAGE = 100


_TICKET_FIELDS_TO_INCLUDE = {
    "fr_escalated",
    "spam",
    "priority",
    "source",
    "status",
    "type",
    "is_escalated",
    "tags",
    "nr_due_by",
    "nr_escalated",
    "cc_emails",
    "fwd_emails",
    "reply_cc_emails",
    "ticket_cc_emails",
    "support_email",
    "to_emails",
}

_SOURCE_NUMBER_TYPE_MAP: dict[int, str] = {
    1: "Email",
    2: "Portal",
    3: "Phone",
    7: "Chat",
    9: "Feedback Widget",
    10: "Outbound Email",
}

_PRIORITY_NUMBER_TYPE_MAP: dict[int, str] = {
    1: "low",
    2: "medium",
    3: "high",
    4: "urgent",
}

_STATUS_NUMBER_TYPE_MAP: dict[int, str] = {
    2: "open",
    3: "pending",
    4: "resolved",
    5: "closed",
}


# TODO: unify this with other generic rate limited requests with retries (e.g. Axero, Notion?)
@retry_builder(tries=3, delay=1, backoff=2)
def _rate_limited_freshdesk_get(
    session: requests.Session, url: str, auth: tuple, params: dict
) -> requests.Response:
    return wrap_request_to_handle_ratelimiting(session.get)(
        url, auth=auth, params=params, timeout=REQUEST_TIMEOUT_SECONDS
    )


def _parse_freshdesk_datetime(raw: str | None) -> datetime | None:
    """Freshdesk timestamps are ISO-8601 with a trailing 'Z'.

    The API documents that fields like ``due_by``/``fr_due_by`` may be returned
    as ``null`` — see https://developers.freshdesk.com/api/. This is also
    significantly more frequent on accounts created after 25 Aug 2025, where
    the new SLA engine recalculates ``due_by`` for a few seconds after every
    ticket update.
    """
    if not raw:
        return None
    return datetime.fromisoformat(raw)


def _create_metadata_from_ticket(ticket: dict) -> dict:
    metadata: dict[str, str | list[str]] = {}
    # Combine all emails into a list so there are no repeated emails
    email_data: set[str] = set()

    for key, value in ticket.items():
        # Skip fields that aren't useful for embedding
        if key not in _TICKET_FIELDS_TO_INCLUDE:
            continue

        # Skip empty fields
        if not value or value == "[]":
            continue

        # Convert strings or lists to strings
        stringified_value: str | list[str]
        if isinstance(value, list):
            stringified_value = [str(item) for item in value]
        else:
            stringified_value = str(value)

        if "email" in key:
            if isinstance(stringified_value, list):
                email_data.update(stringified_value)
            else:
                email_data.add(stringified_value)
        else:
            metadata[key] = stringified_value

    if email_data:
        metadata["emails"] = list(email_data)

    # Convert source numbers to human-parsable string
    if source_number := ticket.get("source"):
        metadata["source"] = _SOURCE_NUMBER_TYPE_MAP.get(
            source_number, "Unknown Source Type"
        )

    # Convert priority numbers to human-parsable string
    if priority_number := ticket.get("priority"):
        metadata["priority"] = _PRIORITY_NUMBER_TYPE_MAP.get(
            priority_number, "Unknown Priority"
        )

    # Convert status to human-parsable string
    if status_number := ticket.get("status"):
        metadata["status"] = _STATUS_NUMBER_TYPE_MAP.get(
            status_number, "Unknown Status"
        )

    due_by = _parse_freshdesk_datetime(ticket.get("due_by"))
    if due_by is not None:
        metadata["overdue"] = str(datetime.now(timezone.utc) > due_by)

    return metadata


def _create_doc_from_ticket(ticket: dict, domain: str) -> Document:
    # Use the ticket description as the text
    text = f"Ticket description: {parse_html_page_basic(ticket.get('description_text', ''))}"
    metadata = _create_metadata_from_ticket(ticket)

    # This is also used in the ID because it is more unique than the just the ticket ID
    link = f"https://{domain}.freshdesk.com/helpdesk/tickets/{ticket['id']}"

    return Document(
        id=_FRESHDESK_ID_PREFIX + link,
        sections=[
            TextSection(
                link=link,
                text=text,
            )
        ],
        source=DocumentSource.FRESHDESK,
        semantic_identifier=ticket["subject"],
        metadata=metadata,
        doc_updated_at=_parse_freshdesk_datetime(ticket.get("updated_at")),
        # NOTE: doc_created_at population not yet verified against live data
        doc_created_at=_parse_freshdesk_datetime(ticket.get("created_at")),
    )


class FreshdeskConnector(PollConnector, LoadConnector):
    def __init__(self, batch_size: int = INDEX_BATCH_SIZE) -> None:
        self.batch_size = batch_size

    def load_credentials(self, credentials: dict[str, str | int]) -> None:
        api_key = credentials.get("freshdesk_api_key")
        domain = credentials.get("freshdesk_domain")
        if not all(isinstance(cred, str) for cred in [domain, api_key]):
            raise ConnectorMissingCredentialError(
                "All Freshdesk credentials must be strings"
            )

        # TODO: Move the domain to the connector-specific configuration instead of part of the credential
        # Then apply normalization and validation against the config
        # Clean and normalize the domain URL
        domain = str(domain).strip().lower()

        # Remove any trailing slashes
        domain = domain.rstrip("/")

        # Remove protocol if present
        if domain.startswith(("http://", "https://")):
            domain = domain.replace("http://", "").replace("https://", "")

        # Remove .freshdesk.com suffix and any API paths if present
        if ".freshdesk.com" in domain:
            domain = domain.split(".freshdesk.com")[0]

        if not domain:
            raise ConnectorMissingCredentialError("Freshdesk domain cannot be empty")

        self.api_key = str(api_key)
        self.domain = domain
        self._session = connector_http_session()

    def _fetch_tickets(
        self,
        start: datetime | None = None,
        end: datetime | None = None,  # noqa: ARG002
    ) -> Iterator[List[dict]]:
        """
        'end' is not currently used, so we may double fetch tickets created after the indexing
        starts but before the actual call is made.

        To use 'end' would require us to use the search endpoint but it has limitations,
        namely having to fetch all IDs and then individually fetch each ticket because there is no
        'include' field available for this endpoint:
        https://developers.freshdesk.com/api/#filter_tickets
        """
        if self.api_key is None or self.domain is None:
            raise ConnectorMissingCredentialError("freshdesk")

        base_url = f"https://{self.domain}.freshdesk.com/api/v2/tickets"
        # Sort by updated_at ascending so the last ticket on each page has the
        # largest updated_at — required to roll the updated_since window
        # forward when we hit the 300-page cap.
        params: dict[str, int | str] = {
            "include": "description",
            "per_page": _FRESHDESK_PER_PAGE,
            "page": 1,
            "order_by": "updated_at",
            "order_type": "asc",
        }

        if start:
            params["updated_since"] = start.isoformat()

        while True:
            # Freshdesk API uses API key as the username and any value as the password.
            response = _rate_limited_freshdesk_get(
                self._session,
                base_url,
                auth=(self.api_key, "CanYouBelieveFreshdeskDoesThis"),
                params=params,
            )
            response.raise_for_status()

            if response.status_code == 204:
                break

            tickets = json.loads(response.content)
            logger.info(
                "Fetched %s tickets from Freshdesk API (Page %s)",
                len(tickets),
                params["page"],
            )

            yield tickets

            if len(tickets) < int(params["per_page"]):
                break

            if int(params["page"]) >= _FRESHDESK_MAX_PAGE:
                # Hit Freshdesk's hard pagination cap. Advance the
                # updated_since window to the last ticket's updated_at and
                # restart from page 1. updated_since is inclusive, so any
                # tickets sharing that exact timestamp will be re-yielded;
                # downstream document upsert dedups by id.
                # technically this breaks if 30,000 tickets have the same
                # updated_at, but I think we'll accept that risk.
                last_updated_at = tickets[-1].get("updated_at")
                if not last_updated_at:
                    logger.warning(
                        "Freshdesk ticket missing updated_at at page cap; "
                        "stopping pagination to avoid infinite loop."
                    )
                    break
                logger.info(
                    "Reached Freshdesk %s-page cap; rolling updated_since "
                    "window forward to %s and restarting pagination.",
                    _FRESHDESK_MAX_PAGE,
                    last_updated_at,
                )
                if last_updated_at == params.get("updated_since"):
                    raise RuntimeError(
                        "Last updated_at is the same as the updated_since window; "
                        "stopping pagination to avoid infinite loop."
                    )
                params["updated_since"] = last_updated_at
                params["page"] = 1
                continue

            params["page"] = int(params["page"]) + 1

    def _process_tickets(
        self, start: datetime | None = None, end: datetime | None = None
    ) -> GenerateDocumentsOutput:
        doc_batch: List[Document | HierarchyNode] = []

        for ticket_batch in self._fetch_tickets(start, end):
            for ticket in ticket_batch:
                doc_batch.append(_create_doc_from_ticket(ticket, self.domain))

                if len(doc_batch) >= self.batch_size:
                    yield doc_batch
                    doc_batch = []

        if doc_batch:
            yield doc_batch

    def load_from_state(self) -> GenerateDocumentsOutput:
        return self._process_tickets()

    def poll_source(
        self, start: SecondsSinceUnixEpoch, end: SecondsSinceUnixEpoch
    ) -> GenerateDocumentsOutput:
        start_datetime = datetime.fromtimestamp(start, tz=timezone.utc)
        end_datetime = datetime.fromtimestamp(end, tz=timezone.utc)

        yield from self._process_tickets(start_datetime, end_datetime)
