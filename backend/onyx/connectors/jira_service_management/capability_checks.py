"""Named indexing checks for Jira Service Management."""

from collections.abc import Callable
from typing import TypeVar

from onyx.connectors.capability_checks.form_state import FormState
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
from onyx.connectors.jira_service_management.connector import resolve_service_desks
from onyx.connectors.jira_service_management.source_operations import (
    JsmApiError,
    JsmCloudIdError,
    JsmSourceOperations,
)
from onyx.connectors.source_operations import SourceOperations

T = TypeVar("T")

_REQUIRED_FIELDS: frozenset[str] = frozenset({"jsm_base_url"})
_PROBE_PAGE_SIZE = 1


def _gateway(context: CapabilityCheckContext) -> JsmSourceOperations:
    gateway: SourceOperations | None = context.source_operations
    if not isinstance(gateway, JsmSourceOperations):
        raise TypeError(
            "Bug: the runner constructs the registered gateway for migrated sources."
        )
    return gateway


def _config(context: CapabilityCheckContext) -> JiraServiceManagementConnectorConfig:
    return form_config(context, JiraServiceManagementConnectorConfig)


def _probe(action: Callable[[], T], failure_prefix: str) -> T:
    try:
        return action()
    except (JsmApiError, JsmCloudIdError) as error:
        raise UnexpectedValidationError(f"{failure_prefix} {error}") from error


class _JsmAuthCheck(CapabilityCheck[JiraServiceManagementConnectorConfig]):
    config_class = JiraServiceManagementConnectorConfig

    def __init__(self) -> None:
        super().__init__(
            capability=CredentialCapability.INDEXING,
            check_id="jsm_auth",
            display_name="Jira Service Management accepts the URL and credentials",
            requires_connector_instance=False,
            requires_fields=_REQUIRED_FIELDS,
            validates_binding=True,
            remediation=(
                "Verify the Jira Service Management site URL, account email (for "
                "Cloud), and API token or PAT."
            ),
        )

    def applies(
        self, form_state: FormState[JiraServiceManagementConnectorConfig]
    ) -> bool:
        return not form_state.config.scoped_token

    def run(self, context: CapabilityCheckContext) -> None:
        gateway = _gateway(context)
        _probe(
            lambda: gateway.verify_auth(fast=True),
            "Jira Service Management rejected the credentials or did not answer.",
        )


class _JsmScopedTokenAuthCheck(CapabilityCheck[JiraServiceManagementConnectorConfig]):
    config_class = JiraServiceManagementConnectorConfig

    def __init__(self) -> None:
        super().__init__(
            capability=CredentialCapability.INDEXING,
            check_id="jsm_scoped_token_auth",
            display_name=(
                "Jira Service Management accepts the URL and scoped API token"
            ),
            requires_connector_instance=False,
            requires_fields=_REQUIRED_FIELDS,
            validates_binding=True,
            remediation=(
                "Verify the Atlassian Cloud site URL and that the scoped API "
                "token grants Jira Service Management read scopes."
            ),
        )

    def applies(
        self, form_state: FormState[JiraServiceManagementConnectorConfig]
    ) -> bool:
        return bool(form_state.config.scoped_token)

    def run(self, context: CapabilityCheckContext) -> None:
        gateway = _gateway(context)
        _probe(
            lambda: gateway.verify_auth(fast=True),
            "Jira Service Management rejected the scoped credential or did not answer.",
        )


class _JsmServiceDeskCheck(CapabilityCheck[JiraServiceManagementConnectorConfig]):
    config_class = JiraServiceManagementConnectorConfig

    def __init__(self) -> None:
        super().__init__(
            capability=CredentialCapability.INDEXING,
            check_id="jsm_service_desk",
            display_name="Configured service desk project is accessible",
            requires_connector_instance=False,
            requires_fields=_REQUIRED_FIELDS,
            depends_on=("jsm_auth", "jsm_scoped_token_auth"),
            remediation=(
                "Check the Service Desk project key, or ensure the credential has "
                "access to at least one Jira Service Management project."
            ),
        )

    def run(self, context: CapabilityCheckContext) -> CheckOutput | None:
        gateway = _gateway(context)
        cfg = _config(context)
        desks = _probe(
            lambda: resolve_service_desks(
                gateway, cfg.service_desk_project_key, fast=True
            ),
            "Could not list Jira Service Management projects.",
        )
        if not desks:
            return CheckOutput(
                advisories=[
                    CheckAdvisory(
                        message=(
                            "No Jira Service Management service desks are visible to "
                            "this account yet."
                        )
                    )
                ]
            )
        return None


class _JsmRequestsCheck(CapabilityCheck[JiraServiceManagementConnectorConfig]):
    config_class = JiraServiceManagementConnectorConfig

    def __init__(self) -> None:
        super().__init__(
            capability=CredentialCapability.INDEXING,
            check_id="jsm_requests",
            display_name="Customer requests and comments are readable",
            requires_connector_instance=False,
            requires_fields=_REQUIRED_FIELDS,
            depends_on=("jsm_service_desk",),
            remediation=(
                "Ensure the account has permission to browse customer requests "
                "and comments in the target Service Desk."
            ),
        )

    def run(self, context: CapabilityCheckContext) -> CheckOutput | None:
        gateway = _gateway(context)
        cfg = _config(context)

        def _read_sample() -> bool:
            desks = resolve_service_desks(
                gateway, cfg.service_desk_project_key, fast=True
            )
            if not desks:
                return False
            desk_id = desks[0].id
            first_page = next(
                gateway.iterate_requests(
                    service_desk_id=desk_id,
                    page_size=_PROBE_PAGE_SIZE,
                    fast=True,
                ),
                None,
            )
            if not first_page:
                return False
            gateway.list_request_comments(
                issue_id_or_key=first_page[0].issue_key,
                include_internal=cfg.include_internal_comments,
                fast=True,
            )
            return True

        if _probe(_read_sample, "Failed to read Jira Service Management requests."):
            return None
        return CheckOutput(
            advisories=[
                CheckAdvisory(
                    message=(
                        "No customer requests found in the sampled service desk, "
                        "so comment reading was not exercised."
                    )
                )
            ]
        )


def build_jsm_indexing_checks() -> list[CapabilityCheck]:
    return [
        _JsmAuthCheck(),
        _JsmScopedTokenAuthCheck(),
        _JsmServiceDeskCheck(),
        _JsmRequestsCheck(),
    ]
