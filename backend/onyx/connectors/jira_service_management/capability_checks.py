"""Named indexing checks for Jira Service Management."""

from collections.abc import Callable
from typing import TypeVar

from onyx.connectors.capability_checks.models import (
    CapabilityCheck,
    CapabilityCheckContext,
    CheckAdvisory,
    CheckOutput,
    CredentialCapability,
    form_config,
)
from onyx.connectors.exceptions import UnexpectedValidationError
from onyx.connectors.jira_service_management.config import (
    JiraServiceManagementConnectorConfig,
)
from onyx.connectors.jira_service_management.models import JsmRequest
from onyx.connectors.jira_service_management.source_operations import (
    JiraServiceManagementSourceOperations,
)

T = TypeVar("T")

REQUIRED_FIELDS: frozenset[str] = frozenset({"jira_base_url", "project_key"})


def gateway_from_context(
    context: CapabilityCheckContext,
) -> JiraServiceManagementSourceOperations:
    if not isinstance(context.source_operations, JiraServiceManagementSourceOperations):
        raise TypeError(
            "Bug: the runner constructs the registered gateway for migrated sources."
        )
    return context.source_operations


def config_from_context(
    context: CapabilityCheckContext,
) -> JiraServiceManagementConnectorConfig:
    return form_config(context, JiraServiceManagementConnectorConfig)


def probe(action: Callable[[], T], denied: str) -> T:
    try:
        return action()
    except RuntimeError as error:
        raise UnexpectedValidationError(f"{denied} {error}") from error


class _SignInCheck(CapabilityCheck[JiraServiceManagementConnectorConfig]):
    config_class = JiraServiceManagementConnectorConfig

    def __init__(self) -> None:
        super().__init__(
            capability=CredentialCapability.INDEXING,
            check_id="jsm_auth",
            display_name="Jira Service Management accepts the site and credential",
            requires_connector_instance=False,
            requires_fields=frozenset({"jira_base_url"}),
            validates_binding=True,
            remediation=(
                "Check the site URL, the account email, and the API token. "
                "For Data Center, check the personal access token."
            ),
        )

    def run(self, context: CapabilityCheckContext) -> None:
        probe(
            gateway_from_context(context).list_service_desks,
            "Jira Service Management did not answer.",
        )


class _RequestsCheck(CapabilityCheck[JiraServiceManagementConnectorConfig]):
    config_class = JiraServiceManagementConnectorConfig

    def __init__(self) -> None:
        super().__init__(
            capability=CredentialCapability.INDEXING,
            check_id="jsm_requests",
            display_name="Customer requests, comments, and status are readable",
            requires_connector_instance=False,
            requires_fields=REQUIRED_FIELDS,
            remediation=(
                "Give the account access to the service desk and permission "
                "to view its customer requests and comments."
            ),
        )

    def run(self, context: CapabilityCheckContext) -> CheckOutput | None:
        gateway = gateway_from_context(context)
        config = config_from_context(context)

        def read_first_request() -> bool:
            desk = gateway.find_service_desk(config.project_key)
            page = gateway.list_requests(desk.id, start=0, limit=1)
            if not page.values:
                return False
            request = JsmRequest.model_validate(page.values[0])
            gateway.get_request(request.issue_key)
            gateway.list_request_comments(request.issue_key)
            gateway.get_request_status(request.issue_key)
            gateway.get_issue_updated(request.issue_key)
            return True

        if probe(read_first_request, "The account cannot read customer requests."):
            return None
        return CheckOutput(
            advisories=[
                CheckAdvisory(
                    message=(
                        "No customer request in this project, so comment and "
                        "status access was not checked."
                    )
                )
            ]
        )


def build_jsm_indexing_checks() -> list[CapabilityCheck]:
    return [_SignInCheck(), _RequestsCheck()]
