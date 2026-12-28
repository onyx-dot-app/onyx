"""Named indexing checks for Zendesk, composed from the gateway's operations.

Indexing needs a credential Zendesk accepts, then readable Help Center articles or
readable tickets and comments, depending on the configured content type.
"""

from collections.abc import Callable
from typing import TypeVar

from onyx.connectors.capability_checks.form_state import FormState
from onyx.connectors.capability_checks.models import (
    CapabilityCheck,
    CapabilityCheckContext,
    CheckAdvisory,
    CheckOutput,
    CredentialCapability,
)
from onyx.connectors.exceptions import UnexpectedValidationError
from onyx.connectors.zendesk.config import ZendeskConnectorConfig, ZendeskContentType
from onyx.connectors.zendesk.source_operations import ZendeskSourceOperations

T = TypeVar("T")

PROBE_PAGE_SIZE: int = 1
_TICKET_SAMPLE_SIZE: int = 10


def gateway_from_context(context: CapabilityCheckContext) -> ZendeskSourceOperations:
    if not isinstance(context.source_operations, ZendeskSourceOperations):
        raise TypeError(
            "Bug: the runner constructs the registered gateway for migrated sources."
        )
    return context.source_operations


def probe(action: Callable[[], T], denied: str) -> T:
    """Validation errors from the gateway already carry a user-facing message,
    so only other failures are wrapped."""
    try:
        return action()
    except (RuntimeError, ValueError, KeyError) as error:
        raise UnexpectedValidationError(f"{denied} {error}") from error


class _TokenCheck(CapabilityCheck[ZendeskConnectorConfig]):
    config_class = ZendeskConnectorConfig

    def __init__(self) -> None:
        super().__init__(
            capability=CredentialCapability.INDEXING,
            check_id="zendesk_token",
            display_name="Zendesk accepts the subdomain and credential",
            requires_connector_instance=False,
            validates_binding=True,
            remediation=(
                "Check the subdomain. For an OAuth client, check its ID and "
                "secret, that its kind is Confidential, and that its allowed "
                "scopes include read. For an API token, check the email of the "
                "user it belongs to, and that the token is active."
            ),
        )

    def run(self, context: CapabilityCheckContext) -> None:
        probe(gateway_from_context(context).get_me, "Zendesk did not answer.")


class _ArticlesCheck(CapabilityCheck[ZendeskConnectorConfig]):
    config_class = ZendeskConnectorConfig

    def __init__(self) -> None:
        super().__init__(
            capability=CredentialCapability.INDEXING,
            check_id="zendesk_articles",
            display_name="Help Center articles are readable",
            requires_connector_instance=False,
            # Waits for the content type, so a credential is not failed for
            # content it will not index.
            requires_connector_config=True,
            remediation=(
                "Use the credential of a Guide admin or an agent who can read the Help "
                "Center."
            ),
        )

    def applies(self, form_state: FormState[ZendeskConnectorConfig]) -> bool:
        return form_state.config.content_type == ZendeskContentType.ARTICLES

    def run(self, context: CapabilityCheckContext) -> CheckOutput | None:
        gateway: ZendeskSourceOperations = gateway_from_context(context)

        def read_first_article() -> str | None:
            """An advisory when the author read was skipped or failed."""
            gateway.list_content_tags(page_size=PROBE_PAGE_SIZE, max_pages=1)
            page = gateway.get_article_page(start_time=0, page_size=PROBE_PAGE_SIZE)
            author_id = page.data[0].get("author_id") if page.data else None
            if not author_id:
                return "No article to read, so author access was not checked."
            if gateway.get_user(user_id=author_id) is None:
                # A deleted author or a passing outage gives None too, so this
                # does not prove a permission problem.
                return (
                    "The sampled article's author could not be read, so that "
                    "document will have no owner. If many documents show no owner, "
                    "check that the credential can read users."
                )
            return None

        advisory: str | None = probe(
            read_first_article, "Zendesk did not return the articles."
        )
        if advisory is None:
            return None
        return CheckOutput(advisories=[CheckAdvisory(message=advisory)])


class _TicketsCheck(CapabilityCheck[ZendeskConnectorConfig]):
    config_class = ZendeskConnectorConfig

    def __init__(self) -> None:
        super().__init__(
            capability=CredentialCapability.INDEXING,
            check_id="zendesk_tickets",
            display_name="Tickets and comments are readable",
            requires_connector_instance=False,
            requires_connector_config=True,
            remediation=(
                "Use the credential of an admin. The ticket export needs admin access, and "
                "the account needs an active Support product."
            ),
        )

    def applies(self, form_state: FormState[ZendeskConnectorConfig]) -> bool:
        return form_state.config.content_type == ZendeskContentType.TICKETS

    def run(self, context: CapabilityCheckContext) -> CheckOutput | None:
        gateway: ZendeskSourceOperations = gateway_from_context(context)

        def read_first_ticket() -> bool:
            """Whether a live ticket's comments were read. The export lists
            deleted tickets, whose comments are gone, so they are skipped."""
            page = gateway.get_ticket_page(start_time=0, per_page=_TICKET_SAMPLE_SIZE)
            live = next(
                (ticket for ticket in page.data if ticket.get("status") != "deleted"),
                None,
            )
            if live is None:
                return False
            gateway.list_ticket_comments(ticket_id=live["id"])
            return True

        if probe(read_first_ticket, "Zendesk did not return the tickets."):
            return None
        return CheckOutput(
            advisories=[
                CheckAdvisory(
                    message="No ticket to read, so comment access was not checked."
                )
            ]
        )


def build_zendesk_indexing_checks() -> list[CapabilityCheck]:
    return [_TokenCheck(), _ArticlesCheck(), _TicketsCheck()]
