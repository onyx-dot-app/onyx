"""Capability checks for the Jira Service Management connector."""

from typing import NoReturn
from urllib.parse import urlparse

from onyx.connectors.capability_checks.form_state import FormState
from onyx.connectors.capability_checks.models import (
    CapabilityCheck,
    CapabilityCheckContext,
    CheckOutput,
    CredentialCapability,
    sign_in_timeout_text,
)
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    InconclusiveValidationError,
    InsufficientPermissionsError,
    NothingToCheckError,
    RateLimitedValidationError,
    TimedOutValidationError,
    UnexpectedValidationError,
    UnreachableValidationError,
)
from onyx.connectors.jira_service_management.config import (
    JiraServiceManagementConnectorConfig,
)
from onyx.connectors.jira_service_management.connector import build_jsm_jql
from onyx.connectors.jira_service_management.models import (
    JsmCustomerRequest,
    JsmProjectIssuePage,
)
from onyx.connectors.jira_service_management.source_operations import (
    JiraServiceManagementSourceOperations,
    JsmApiError,
    JsmCloudIdError,
    JsmConnectionError,
    JsmTimeoutError,
    is_cloud_gateway,
    jsm_error_message,
)
from onyx.connectors.models import CheckRowText
from onyx.connectors.source_operations import SourceOperations

SIGN_IN_CHECK_IDS: tuple[str, str] = ("jsm_auth", "jsm_scoped_token_auth")
_DOCS_LINK = "https://docs.onyx.app/admins/connectors/official/jira_service_management"
_SITE_FIELDS: frozenset[str] = frozenset({"jira_base_url"})
_PROJECT_FIELDS: frozenset[str] = frozenset({"jira_base_url", "project_key"})
_CLOUD_HOST_SUFFIX = ".atlassian.net"
_SCOPE_MISMATCH_TEXT = "scope does not match"
_TENANT_INFO_PATH = "/_edge/tenant_info"
_SIGN_IN_REFUSED_STATUSES = frozenset({401, 403, 404})
_ERROR_DETAIL_CHARS = 300
_SAMPLE_PROJECT_ISSUES = 5

_TIMEOUT_TEXT = CheckRowText(
    summary="Timed out",
    description=(
        "The check stopped because Jira Service Management did not answer in time.\n"
        "Re-run the checks."
    ),
)
_SIGN_IN_TIMEOUT_TEXT = sign_in_timeout_text("Jira Service Management")


def _gateway(context: CapabilityCheckContext) -> JiraServiceManagementSourceOperations:
    gateway: SourceOperations | None = context.source_operations
    if not isinstance(gateway, JiraServiceManagementSourceOperations):
        raise TypeError(
            "Bug: The runner constructs the registered gateway for migrated sources."
        )
    return gateway


def _is_cloud_site(config: JiraServiceManagementConnectorConfig) -> bool:
    host: str = urlparse(config.jira_base_url).hostname or ""
    return host.endswith(_CLOUD_HOST_SUFFIX)


def _error_detail(error: JsmApiError) -> str:
    return (jsm_error_message(error.body) or error.body or str(error))[
        :_ERROR_DETAIL_CHARS
    ]


def _raise_for_api_error(
    error: JsmApiError,
    *,
    denied: str,
    denied_row: CheckRowText | None = None,
    not_found: str | None = None,
    not_found_row: CheckRowText | None = None,
) -> NoReturn:
    if isinstance(error, JsmTimeoutError):
        raise TimedOutValidationError(
            f"{error}. Run the checks again.",
            summary=_TIMEOUT_TEXT.summary,
            description=_TIMEOUT_TEXT.description,
        ) from error
    if isinstance(error, JsmConnectionError):
        raise UnreachableValidationError(
            f"Onyx cannot connect to Jira Service Management: {error}",
            summary="Cannot reach Jira Service Management",
            description="Connection to the Jira site failed.\nCheck Jira Base URL.",
        ) from error

    status = error.status_code
    detail = _error_detail(error)
    denied = denied.rstrip(".")

    if status == 401 and _SCOPE_MISMATCH_TEXT in (error.body or ""):
        raise InsufficientPermissionsError(
            f"{denied}. The scoped API token lacks a required Jira / JSM scope (HTTP 401).",
            summary="Token lacks a required scope",
            description=(
                "The scoped token signed in but lacks a required read scope. (HTTP 401)\n"
                "Grant both read:servicedesk-request and read:jira-work scopes."
            ),
        ) from error
    if status == 401:
        raise CredentialExpiredError(
            "Jira Service Management rejected the credential (HTTP 401).",
            summary="Jira Service Management rejected the token",
            description=(
                "The token was rejected. (HTTP 401)\n"
                "Create a new token and verify the account email for Cloud."
            ),
        ) from error
    if status == 403:
        raise InsufficientPermissionsError(
            f"{denied} (HTTP 403).",
            summary=denied_row.summary if denied_row else None,
            description=denied_row.description if denied_row else None,
        ) from error
    if status == 404 and not_found is not None:
        raise ConnectorValidationError(
            f"{not_found.rstrip('.')} (HTTP 404).",
            summary=not_found_row.summary if not_found_row else None,
            description=not_found_row.description if not_found_row else None,
        ) from error
    if status == 429:
        raise RateLimitedValidationError(
            "Jira Service Management rate limited the check. Retry in a minute.",
            summary="Rate limited by Jira Service Management",
            description=(
                "Jira Service Management limited requests. (HTTP 429)\n"
                "Wait a minute, then re-run."
            ),
        ) from error
    if status is not None and 200 <= status < 300:
        raise UnreachableValidationError(
            f"Jira Service Management API was not found at this URL (HTTP {status}): {detail}",
            summary="Site did not answer like Jira Service Management",
            description=(
                "The site returned a non-API response instead of JSM JSON.\n"
                "Check Jira Base URL."
            ),
        ) from error
    raise UnexpectedValidationError(
        f"Unexpected Jira Service Management response (HTTP {status}): {detail}",
        summary="Unexpected response from Jira Service Management",
        description=(
            f"Jira Service Management returned HTTP {status}.\nRe-run the checks."
        ),
    ) from error


class _JsmSignInCheck(CapabilityCheck[JiraServiceManagementConnectorConfig]):
    config_class = JiraServiceManagementConnectorConfig

    def __init__(self, *, scoped: bool) -> None:
        self._scoped = scoped
        super().__init__(
            capability=CredentialCapability.INDEXING,
            check_id="jsm_scoped_token_auth" if scoped else "jsm_auth",
            row_id="jsm_auth" if scoped else None,
            display_name="Sign in to Jira Service Management",
            requires_connector_instance=False,
            requires_fields=_SITE_FIELDS,
            docs_link=_DOCS_LINK,
            validates_binding=True,
            fails_when_unreachable=True,
            timeout_text=_SIGN_IN_TIMEOUT_TEXT,
            remediation=(
                "Check the site URL and API token. Atlassian Cloud requires the "
                "account email and API token; Data Center uses a personal access token."
            ),
        )

    def applies(
        self, form_state: FormState[JiraServiceManagementConnectorConfig]
    ) -> bool:
        return form_state.config.scoped_token == self._scoped

    def run(self, context: CapabilityCheckContext) -> CheckOutput:
        gateway = _gateway(context)
        config = self.config(context)
        try:
            page = gateway.list_service_desks(limit=1, fast=True)
            return CheckOutput(
                summary=(
                    "Signed in"
                    if page.values
                    else "Signed in (no service desks listed)"
                )
            )
        except JsmCloudIdError as e:
            raise ConnectorValidationError(
                f"Onyx cannot get the Atlassian cloud id of {config.jira_base_url}. "
                "Scoped tokens work only with Atlassian Cloud.",
                summary="Site returned no cloud ID",
                description=(
                    "Scoped tokens require an Atlassian Cloud site.\n"
                    "Check Jira Base URL."
                ),
            ) from e
        except JsmTimeoutError as e:
            raise TimedOutValidationError(
                f"{config.jira_base_url} did not answer in time: {e}",
                summary=_SIGN_IN_TIMEOUT_TEXT.summary,
                description=_SIGN_IN_TIMEOUT_TEXT.description,
            ) from e
        except JsmConnectionError as e:
            raise UnreachableValidationError(
                f"Onyx cannot connect to {config.jira_base_url}. Check the site URL.",
                summary="Cannot reach Jira Service Management",
                description=(
                    "The connection to Jira Base URL failed.\nCheck Jira Base URL."
                ),
            ) from e
        except JsmApiError as e:
            self._handle_sign_in_error(config, gateway, e)

    def _handle_sign_in_error(
        self,
        config: JiraServiceManagementConnectorConfig,
        gateway: JiraServiceManagementSourceOperations,
        error: JsmApiError,
    ) -> NoReturn:
        if (
            self._scoped
            and _TENANT_INFO_PATH in (error.url or "")
            and error.status_code is not None
            and 400 <= error.status_code < 500
            and error.status_code != 429
        ):
            raise ConnectorValidationError(
                f"{config.jira_base_url} did not return Atlassian tenant info.",
                summary="Site is not an Atlassian Cloud site",
                description=(
                    "Scoped tokens work only with Atlassian Cloud.\n"
                    "Check Jira Base URL."
                ),
            ) from error
        if (
            not is_cloud_gateway(gateway)
            and (self._scoped or _is_cloud_site(config))
            and error.status_code in _SIGN_IN_REFUSED_STATUSES
        ):
            raise ConnectorValidationError(
                "Atlassian Cloud requires an account email alongside the API token.",
                summary="Account has no email for Atlassian Cloud",
                description=(
                    "Atlassian Cloud signs in with an email and token.\n"
                    "Edit the credential to add the account email."
                ),
            ) from error
        _raise_for_api_error(
            error,
            denied=(
                "The credential signed in, but its account cannot access Jira "
                "Service Management on this site"
            ),
            denied_row=CheckRowText(
                summary="Account has no Jira Service Management access",
                description=(
                    "The token signed in, but the account cannot access JSM. (HTTP 403)"
                ),
            ),
            not_found=(
                f"No Jira Service Management API found at {config.jira_base_url}"
            ),
            not_found_row=CheckRowText(
                summary="No Jira Service Management API at this URL",
                description=(
                    "Jira Base URL does not expose the JSM REST API. (HTTP 404)\n"
                    "Verify the site URL and that JSM is installed."
                ),
            ),
        )


class _ServiceDeskCheck(CapabilityCheck[JiraServiceManagementConnectorConfig]):
    config_class = JiraServiceManagementConnectorConfig

    def __init__(self) -> None:
        super().__init__(
            capability=CredentialCapability.INDEXING,
            check_id="jsm_service_desk",
            display_name="Configured service desk project is accessible",
            requires_connector_instance=False,
            requires_fields=_PROJECT_FIELDS,
            depends_on=SIGN_IN_CHECK_IDS,
            docs_link=_DOCS_LINK,
            reports_field="project_key",
            timeout_text=_TIMEOUT_TEXT,
            remediation=(
                "Check the service desk project key and verify that the token's "
                "account has access to that Jira Service Management project."
            ),
        )

    def run(self, context: CapabilityCheckContext) -> CheckOutput:
        gateway = _gateway(context)
        config = self.config(context)
        project_key = config.project_key.strip()
        try:
            desk = gateway.get_service_desk(
                project_key_or_id=project_key,
                fast=True,
            )
        except JsmApiError as e:
            _raise_for_api_error(
                e,
                denied=f"The account cannot access service desk '{project_key}'",
                denied_row=CheckRowText(
                    summary="No access to service desk project",
                    description=(
                        f"The account cannot view service desk {project_key}. "
                        "(HTTP 403)"
                    ),
                ),
                not_found=f"Service desk project '{project_key}' was not found",
                not_found_row=CheckRowText(
                    summary="Service desk project not found",
                    description=(
                        f"No JSM service desk matches '{project_key}'. (HTTP 404)\n"
                        "Verify the project key and project permissions."
                    ),
                ),
            )
        return CheckOutput(
            summary=f"Found service desk {desk.project_name} ({desk.project_key})"
        )


def _sample_page_has_more(page: JsmProjectIssuePage) -> bool:
    if page.is_last is True:
        return False
    if page.next_page_token or page.is_last is False:
        return True
    if page.total is not None:
        return page.start_at + len(page.issues) < page.total
    return len(page.issues) >= _SAMPLE_PROJECT_ISSUES


class _TicketsCheck(CapabilityCheck[JiraServiceManagementConnectorConfig]):
    config_class = JiraServiceManagementConnectorConfig

    def __init__(self) -> None:
        super().__init__(
            capability=CredentialCapability.INDEXING,
            check_id="jsm_tickets",
            display_name="Service desk tickets, comments, and SLAs are readable",
            requires_connector_instance=False,
            requires_fields=_PROJECT_FIELDS,
            depends_on=("jsm_service_desk",),
            docs_link=_DOCS_LINK,
            timeout_text=_TIMEOUT_TEXT,
            remediation=(
                "Verify the account has permission to search issues and read "
                "tickets, comments, and SLAs in the configured Jira Service "
                "Management project."
            ),
        )

    def run(self, context: CapabilityCheckContext) -> CheckOutput:
        gateway = _gateway(context)
        config = self.config(context)
        project_key = config.project_key.strip()
        try:
            desk = gateway.get_service_desk(
                project_key_or_id=project_key,
                fast=True,
            )
            page = gateway.search_project_issues(
                jql=build_jsm_jql(project_key=desk.project_key),
                max_results=_SAMPLE_PROJECT_ISSUES,
                fast=True,
            )
            if not page.issues:
                raise NothingToCheckError(
                    f"Service desk '{desk.project_key}' currently has no tickets.",
                    summary="No tickets found to check",
                    description=(
                        f"Service desk {desk.project_key} has no visible tickets yet."
                    ),
                )
            sample: JsmCustomerRequest | None = None
            for issue in page.issues:
                try:
                    sample = gateway.get_request(issue_key=issue.key, fast=True)
                    break
                except JsmApiError as e:
                    if e.status_code == 404:
                        continue
                    raise
            if sample is None:
                if _sample_page_has_more(page):
                    raise InconclusiveValidationError(
                        f"Checked the first {len(page.issues)} issues in "
                        f"'{desk.project_key}' and none were customer requests, "
                        "while more issues remain.",
                        summary="No customer requests in sampled issues",
                        description=(
                            f"None of the first {len(page.issues)} issues in "
                            f"{desk.project_key} are customer requests, and more "
                            "issues remain unexamined."
                        ),
                    )
                raise NothingToCheckError(
                    f"Service desk '{desk.project_key}' has no customer requests to check.",
                    summary="No customer requests found to check",
                    description=(
                        f"Service desk {desk.project_key} has no visible customer requests."
                    ),
                )
            gateway.list_request_comments(
                issue_key=sample.issue_key,
                include_internal=config.include_internal_comments,
                limit=1,
                fast=True,
            )
            if config.include_sla:
                gateway.list_request_slas(
                    issue_key=sample.issue_key,
                    limit=1,
                    fast=True,
                )
            return CheckOutput(summary=f"Verified ticket access ({sample.issue_key})")
        except JsmApiError as e:
            _raise_for_api_error(
                e,
                denied=f"The account cannot read tickets in '{project_key}'",
                denied_row=CheckRowText(
                    summary="Cannot read service desk tickets",
                    description=(
                        f"The account cannot read tickets in {project_key}. (HTTP 403)"
                    ),
                ),
            )


def build_jira_service_management_indexing_checks() -> list[CapabilityCheck]:
    return [
        _JsmSignInCheck(scoped=False),
        _JsmSignInCheck(scoped=True),
        _ServiceDeskCheck(),
        _TicketsCheck(),
    ]
