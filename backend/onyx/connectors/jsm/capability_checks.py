"""Named indexing checks for the Jira Service Management connector.

Indexing needs a credential JSM accepts (an account email and an API token
for Cloud, a personal access token for Data Center), the service desks the
credential can see, and requests with their comments and attachments
readable in the configured scope. JSM has no permission sync, so only the
indexing checks register.

Each check makes small probes (one issue, one desk page) with the gateway
operations that its sync calls, with ``fast=True``: a request that Jira does
not answer in time raises ``JsmTimeoutError``, and the check ends instead of
waiting for its hang guard.

The gateway reaches the site through the bound config fields
(``jsm_base_url``, ``scoped_token``), so every check requires
``jsm_base_url``. The credential picks the API family: an account email means
Jira Cloud (REST v3, enhanced search and bulk fetch), a token alone means
Jira Data Center (REST v2 search). The JQL check calls the operations of
that family, as the connector does.

The indexing scope follows the connector's precedence: JQL query, then
project, then every project behind a service desk. A blank mode field means
"not this mode", so the mode checks use ``applies`` instead of
``requires_fields``.
"""

import time
from typing import Any, NoReturn
from urllib.parse import urlparse

import requests

from onyx.connectors.capability_checks.form_state import FormState
from onyx.connectors.capability_checks.models import (
    CapabilityCheck,
    CapabilityCheckContext,
    CheckAdvisory,
    CheckOutput,
    CredentialCapability,
    sign_in_timeout_text,
)
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    InsufficientPermissionsError,
    RateLimitedValidationError,
    TimedOutValidationError,
    UnexpectedValidationError,
    UnreachableValidationError,
)
from onyx.connectors.jira.models import JiraIssueIdPage, JiraSampledIssue
from onyx.connectors.jsm.config import JsmConnectorConfig
from onyx.connectors.jsm.models import JsmServiceDeskPage
from onyx.connectors.jsm.source_operations import (
    JsmApiError,
    JsmSourceOperations,
    JsmTimeoutError,
    JsmUnencryptedSiteError,
)
from onyx.connectors.models import CheckRowText, counted, fit_summary
from onyx.connectors.source_operations import SourceOperations

_DOCS_LINK = "https://docs.onyx.app/admins/connectors/official/jsm"
_TIMEOUT_TEXT = CheckRowText(
    summary="Timed out",
    description=(
        "The check stopped because Jira did not answer in time.\nRe-run the checks."
    ),
)
_SIGN_IN_TIMEOUT_TEXT = sign_in_timeout_text("Jira Service Management")
_SITE_FIELDS = frozenset({"jsm_base_url"})
_ERROR_DETAIL_CHARS = 300
_CLOUD_HOST_SUFFIX = ".atlassian.net"
_RATE_LIMITED_STATUS = 429
# Statuses at which a Cloud site turns away a credential without an email.
_SIGN_IN_REFUSED_STATUSES = frozenset({401, 403, 404})
# Issue ids the Cloud sample search reads. An issue can leave the scope between
# the search and the fetch, so the check fetches a few and reads the first.
_SAMPLE_ISSUE_IDS = 5

_DEPENDS_ON: dict[str, tuple[str, ...]] = {
    "jsm_desks": ("jsm_auth",),
    "jsm_project": ("jsm_desks",),
    "jsm_jql_query": ("jsm_desks",),
    "jsm_request_content": (
        "jsm_auth",
        "jsm_desks",
        "jsm_project",
        "jsm_jql_query",
    ),
}


def _gateway(context: CapabilityCheckContext) -> JsmSourceOperations:
    gateway: SourceOperations | None = context.source_operations
    if not isinstance(gateway, JsmSourceOperations):
        raise TypeError(
            "Bug: The runner constructs the registered gateway for migrated sources."
        )
    return gateway


def _project_key(config: JsmConnectorConfig) -> str:
    return (config.project_key or "").strip()


def _jql(config: JsmConnectorConfig) -> str:
    return (config.jql_query or "").strip()


def _scope_jql(gateway: JsmSourceOperations, config: JsmConnectorConfig) -> str:
    """The query of a full indexing run: the configured scope, from the epoch
    to now. Mirrors the connector's resolution, so the sample probes the
    scope indexing would search: JQL query, then project, then every
    project behind a service desk the credential can see."""
    end: int = int(time.time() * 1000)
    time_jql: str = f"updated >= 0 AND updated <= {end}"
    jql: str = _jql(config)
    if jql:
        return f"({jql}) AND {time_jql}"
    project_key: str = _project_key(config)
    if project_key:
        return f'project = "{project_key}" AND {time_jql}'
    # No scope field configured: the same project list the connector
    # resolves from the service desks.
    project_keys: list[str] = gateway.list_service_desk_project_keys(fast=True)
    if not project_keys:
        # No desk is visible, so the indexing scope is empty; the time
        # filter alone is the best a sample can probe.
        return time_jql
    if len(project_keys) == 1:
        return f'project = "{project_keys[0]}" AND {time_jql}'
    quoted = ", ".join(f'"{k}"' for k in project_keys)
    return f"project in ({quoted}) AND {time_jql}"


def _is_cloud_site(config: JsmConnectorConfig) -> bool:
    host: str = urlparse(config.jsm_base_url).hostname or ""
    return host.endswith(_CLOUD_HOST_SUFFIX)


def _error_detail(error: JsmApiError) -> str:
    return (error.body or str(error))[:_ERROR_DETAIL_CHARS]


def _raise_for_timeout(error: JsmTimeoutError) -> NoReturn:
    """INCOMPLETE: a slow Jira says nothing about the credential."""
    raise TimedOutValidationError(
        f"{error} Run the checks again, or check the status of Jira.",
        summary=_TIMEOUT_TEXT.summary,
        description=_TIMEOUT_TEXT.description,
    ) from error


def _raise_for_api_error(
    error: JsmApiError,
    *,
    denied: str,
    denied_row: CheckRowText | None = None,
    not_found: str | None = None,
    not_found_row: CheckRowText | None = None,
    bad_request: str | None = None,
    bad_request_row: CheckRowText | None = None,
) -> NoReturn:
    """Maps a JSM API error onto the validation-exception family. ``denied``
    explains a 403 (or a scoped token without the scope) for this probe; each
    ``*_row`` is the row text of that outcome."""
    if isinstance(error, JsmTimeoutError):
        _raise_for_timeout(error)
    if isinstance(error, JsmUnencryptedSiteError):
        # Re-running cannot fix a URL: the config tells the admin what to
        # change.
        raise ConnectorValidationError(
            "The Jira site URL is not HTTPS. Enter the site URL starting "
            "with https://.",
            summary="Site URL is not HTTPS",
            description=(
                "The connector sends the credential with every request, so "
                "the site URL must use HTTPS.\n"
                "Enter the site URL starting with https://, then re-run the "
                "checks."
            ),
        ) from error
    status: int | None = error.status_code
    detail: str = _error_detail(error)
    if status == 401:
        raise CredentialExpiredError(
            "Jira rejected the credential (HTTP 401). The token is wrong, "
            "expired, or revoked, or the email does not match the token's "
            "account.",
            summary="Jira rejected the token",
            description=(
                "Jira did not accept the token. (HTTP 401)\n"
                "Create a new token. For Jira Cloud, enter it with its owner's "
                "email."
            ),
        ) from error
    if status == 403:
        raise InsufficientPermissionsError(
            f"{denied.rstrip('.')} (HTTP 403).",
            summary=denied_row.summary if denied_row else None,
            description=denied_row.description if denied_row else None,
        ) from error
    if status == 404 and not_found is not None:
        raise ConnectorValidationError(
            f"{not_found.rstrip('.')} (HTTP 404).",
            summary=not_found_row.summary if not_found_row else None,
            description=not_found_row.description if not_found_row else None,
        ) from error
    if status == 400 and bad_request is not None:
        raise ConnectorValidationError(
            f"{bad_request} (HTTP 400): {detail}",
            summary=bad_request_row.summary if bad_request_row else None,
            description=bad_request_row.description if bad_request_row else None,
        ) from error
    if status == _RATE_LIMITED_STATUS:
        raise RateLimitedValidationError(
            "Jira rate limited the check. Run the checks again in a minute.",
            summary="Rate limited by Jira",
            description=(
                "Jira limited the number of requests. (HTTP 429)\n"
                "Wait a minute, then re-run."
            ),
        ) from error
    raise UnexpectedValidationError(
        f"Unexpected Jira response (HTTP {status}): {detail}",
        summary="Unexpected response from Jira",
        description=(
            "Jira answered with an error this check does not expect. "
            f"(HTTP {status})\nRe-run the checks."
        ),
    ) from error


def _issue_label(issue: dict[str, Any]) -> str:
    return str(issue.get("key") or issue.get("id") or "?")


def _search_one_issue(
    gateway: JsmSourceOperations, jql: str
) -> JiraSampledIssue | None:
    """The first issue the query matches, with all fields, read through the
    API family the connector uses. None when the query matches no issue.
    Raises ``JsmApiError``."""
    if gateway.is_cloud(fast=True):
        page: JiraIssueIdPage = gateway.search_issue_ids(
            jql=jql, max_results=_SAMPLE_ISSUE_IDS, fast=True
        )
        if not page.issue_ids:
            return None
        issues: list[dict[str, Any]] = gateway.bulk_fetch_issues(
            issue_ids=page.issue_ids, fast=True
        )
        return JiraSampledIssue(
            issue=issues[0] if issues else None, issue_ids=page.issue_ids
        )
    issues = gateway.search_issues(jql=jql, start_at=0, max_results=1, fast=True)
    if not issues:
        return None
    return JiraSampledIssue(issue=issues[0], issue_ids=[_issue_label(issues[0])])


def _desk_id_for_project(
    gateway: JsmSourceOperations, project_key: str | None
) -> str | None:
    """The id of the service desk of ``project_key``, or None when no desk of
    the credential belongs to the project. Raises ``JsmApiError``."""
    if not project_key:
        return None
    start = 0
    while True:
        page: JsmServiceDeskPage = gateway.list_service_desks(start=start, fast=True)
        for desk in page.desks:
            if desk.get("projectKey") == project_key:
                desk_id: Any = desk.get("id")
                return str(desk_id) if desk_id is not None else None
        if page.is_last_page:
            return None
        start += len(page.desks)


class _JsmCheck(CapabilityCheck[JsmConnectorConfig]):
    config_class = JsmConnectorConfig

    def __init__(
        self,
        *,
        check_id: str,
        display_name: str,
        remediation: str,
        required: bool = True,
        validates_binding: bool = False,
        fails_when_unreachable: bool = False,
        timeout_text: CheckRowText = _TIMEOUT_TEXT,
    ) -> None:
        super().__init__(
            capability=CredentialCapability.INDEXING,
            check_id=check_id,
            display_name=display_name,
            required=required,
            requires_connector_instance=False,
            requires_fields=_SITE_FIELDS,
            remediation=remediation,
            docs_link=_DOCS_LINK,
            validates_binding=validates_binding,
            fails_when_unreachable=fails_when_unreachable,
            depends_on=_DEPENDS_ON.get(check_id, ()),
            timeout_text=timeout_text,
        )


class _JsmSignInCheck(_JsmCheck):
    """Signs in the way the connector does: the credential reads the Jira
    projects (Cloud v3 or Data Center v2), which only a token the site
    accepts reaches."""

    def __init__(self) -> None:
        super().__init__(
            check_id="jsm_auth",
            display_name="Sign in to Jira Service Management",
            remediation=(
                "Jira Cloud: enter the email of the token's Atlassian account "
                "and an API token. Jira Data Center: leave the email empty and "
                "use a personal access token. Check the site URL, and create a "
                "new token if it expired."
            ),
            validates_binding=True,
            fails_when_unreachable=True,
            timeout_text=_SIGN_IN_TIMEOUT_TEXT,
        )

    def run(self, context: CapabilityCheckContext) -> CheckOutput:
        gateway: JsmSourceOperations = _gateway(context)
        config: JsmConnectorConfig = self.config(context)
        try:
            cloud: bool = gateway.is_cloud(fast=True)
            gateway.list_projects(fast=True)
            return CheckOutput(
                summary="Signed in to Jira Cloud" if cloud else "Signed in to Jira"
            )
        except (JsmTimeoutError, requests.Timeout) as e:
            # A raw Timeout comes from the scoped token's cloud id lookup.
            raise TimedOutValidationError(
                f"{config.jsm_base_url} did not answer the sign-in in time: {e}",
                summary=_SIGN_IN_TIMEOUT_TEXT.summary,
                description=_SIGN_IN_TIMEOUT_TEXT.description,
            ) from e
        except requests.ConnectionError as e:
            raise UnreachableValidationError(
                f"Onyx cannot connect to {config.jsm_base_url}. Check the site URL.",
                summary="Cannot reach Jira",
                description=(
                    "The connection to JSM Base URL failed.\nCheck JSM Base URL."
                ),
            ) from e
        except JsmApiError as e:
            self._raise_for_sign_in_error(gateway, config, e)
        except (ValueError, KeyError) as e:
            raise ConnectorValidationError(
                f"{config.jsm_base_url} did not answer like Jira: {e}",
                summary="Site did not answer like Jira",
                description=(
                    "The site answered with data that is not a Jira API response, "
                    "for example a login page."
                ),
            ) from e

    def _raise_for_sign_in_error(
        self,
        gateway: JsmSourceOperations,
        config: JsmConnectorConfig,
        error: JsmApiError,
    ) -> NoReturn:
        # Only a refusal means the missing email: a rate limit or a server
        # error says nothing about it.
        cloud_credential: bool = gateway.is_cloud(fast=True)
        if (
            not cloud_credential
            and _is_cloud_site(config)
            and error.status_code in _SIGN_IN_REFUSED_STATUSES
        ):
            raise ConnectorValidationError(
                "Jira Cloud needs the email of the token's Atlassian account "
                "with the API token, but this credential has no email. Edit the "
                "credential and add the email.",
                summary="Account has no email for Jira Cloud",
                description=(
                    "Jira Cloud signs in with an email and a token, but this "
                    "account has only a token."
                ),
            ) from error
        if cloud_credential and error.status_code == 404:
            raise ConnectorValidationError(
                f"{config.jsm_base_url} has no Jira Cloud REST API (v3). For "
                "Jira Data Center, leave the email empty and use a personal "
                "access token. For Jira Cloud, check the site URL "
                "(https://your-domain.atlassian.net).",
                summary="No Jira Cloud API at this URL",
                description=(
                    "The site at JSM Base URL does not answer the Jira Cloud API. "
                    "(HTTP 404)"
                ),
            ) from error
        _raise_for_api_error(
            error,
            denied=(
                "The credential signs in, but Jira does not let its account use "
                "Jira on this site. Give the account Jira product access"
            ),
            denied_row=CheckRowText(
                summary="Account has no Jira access on this site",
                description=(
                    "The token signs in, but its account cannot use Jira on this "
                    "site. (HTTP 403)"
                ),
            ),
            not_found=(
                f"Jira has no REST API at {config.jsm_base_url}. Check the site URL"
            ),
            not_found_row=CheckRowText(
                summary="No Jira API at this URL",
                description=(
                    "JSM Base URL does not point to a Jira REST API. (HTTP 404)\n"
                    "Check JSM Base URL, and include the context path if Jira "
                    "runs under one (e.g. https://example.com/jira)."
                ),
            ),
        )


class _JsmDesksCheck(_JsmCheck):
    """The service desks the credential can see: without one, the connector
    resolves no project and indexes nothing."""

    def __init__(self) -> None:
        super().__init__(
            check_id="jsm_desks",
            display_name="Find service desks",
            remediation=(
                "Give the token's account access to the service desks to index. "
                "Scoped API token: the read scopes in the Onyx JSM docs."
            ),
        )

    def run(self, context: CapabilityCheckContext) -> CheckOutput:
        gateway: JsmSourceOperations = _gateway(context)
        try:
            gateway.list_service_desks(start=0, limit=1, fast=True)
            keys: list[str] = gateway.list_service_desk_project_keys(fast=True)
        except JsmApiError as e:
            _raise_for_api_error(
                e,
                denied=(
                    "The credential cannot list Jira Service Management service desks"
                ),
                denied_row=CheckRowText(
                    summary="Account cannot list service desks",
                    description=("Jira refused the service desk listing. (HTTP 403)"),
                ),
            )
        if not keys:
            raise InsufficientPermissionsError(
                "No service desk is visible to this credential, so JSM resolves "
                "no project and indexes nothing. Give the token's account access "
                "to a service desk.",
                summary="No service desks visible",
                description="The account can see no service desk.",
            )
        return CheckOutput(
            summary=f"{counted(len(keys), 'project', 'projects')} visible"
        )


class _JsmProjectCheck(_JsmCheck):
    def __init__(self) -> None:
        super().__init__(
            check_id="jsm_project",
            display_name="Find selected project",
            remediation=(
                "Use the project key, not the project name (e.g. `PROJ`), and "
                "give the token's account Browse Projects on the project."
            ),
        )

    def applies(self, form_state: FormState[JsmConnectorConfig]) -> bool:
        config: JsmConnectorConfig = form_state.config
        return bool(_project_key(config)) and not _jql(config)

    def run(self, context: CapabilityCheckContext) -> CheckOutput:
        config: JsmConnectorConfig = self.config(context)
        project_key: str = _project_key(config)
        try:
            project: dict[str, Any] = _gateway(context).get_project(
                project_key=project_key, fast=True
            )
        except JsmApiError as e:
            if e.status_code == 404:
                raise ConnectorValidationError(
                    f"No project with the key `{project_key}` is visible to this "
                    "credential. Check the key, or give the token's account "
                    "Browse Projects on the project.",
                    summary=f"Project {project_key} not found",
                    description=(
                        "No project with this key is visible to the account. "
                        "(HTTP 404)\nEnter the project key, not the project name, "
                        "in Project Key (e.g. PROJ)."
                    ),
                ) from e
            _raise_for_api_error(
                e,
                denied=f"The credential cannot read the project `{project_key}`",
                denied_row=CheckRowText(
                    summary=f"Account cannot read {project_key}",
                    description=(
                        "Jira refused access to the selected project. (HTTP 403)\n"
                        "Give the token's account Browse Projects on the project."
                    ),
                ),
            )
        return CheckOutput(
            summary=f"Found project {project.get('name') or project_key}"
        )


class _JqlQueryCheck(_JsmCheck):
    def __init__(self) -> None:
        super().__init__(
            check_id="jsm_jql_query",
            display_name="Run JQL query",
            remediation=(
                "Test the query in Jira's issue search. Quote values that are "
                'reserved JQL words (e.g. project = "AS"). Use no ORDER BY.'
            ),
        )

    def applies(self, form_state: FormState[JsmConnectorConfig]) -> bool:
        return bool(_jql(form_state.config))

    def run(self, context: CapabilityCheckContext) -> CheckOutput:
        config: JsmConnectorConfig = self.config(context)
        gateway: JsmSourceOperations = _gateway(context)
        try:
            sample: JiraSampledIssue | None = _search_one_issue(
                gateway, _scope_jql(gateway, config)
            )
        except JsmApiError as e:
            _raise_for_api_error(
                e,
                denied="The credential cannot search Jira issues",
                denied_row=CheckRowText(
                    summary="Account cannot search issues",
                    description=(
                        "Jira refused the issue search. (HTTP 403)\n"
                        "Give the token's account Browse Projects on the projects "
                        "to index."
                    ),
                ),
                bad_request="Jira rejected the JQL query",
                bad_request_row=CheckRowText(
                    summary="Jira rejected the query",
                    description=(
                        f"Jira cannot run the JQL query: {_error_detail(e)} "
                        "(HTTP 400)\nTest the query in Jira's issue search."
                    ),
                ),
            )
        if sample is None:
            raise ConnectorValidationError(
                "The JQL query matched no issue that this credential can read. "
                "Jira accepted the query. If issues exist, check the query.",
                summary="Query matches no issues",
                description=(
                    "Jira accepts the query, but it matches no issue the account "
                    "can read."
                ),
            )
        return CheckOutput(summary="Query matches issues")


class _JsmRequestContentCheck(_JsmCheck):
    """Reads the first in-scope request and the servicedeskapi data the
    document is built from: its comments and its attachment metadata."""

    def __init__(self) -> None:
        super().__init__(
            check_id="jsm_request_content",
            display_name="Read request content",
            remediation=(
                "Give the token's account Browse Projects on the projects to "
                "index, and agent or customer access to the requests of the "
                "service desks to index."
            ),
        )

    def run(self, context: CapabilityCheckContext) -> CheckOutput:
        config: JsmConnectorConfig = self.config(context)
        gateway: JsmSourceOperations = _gateway(context)
        try:
            sample: JiraSampledIssue | None = gateway.sample_issue(
                jql=_scope_jql(gateway, config),
                max_results=_SAMPLE_ISSUE_IDS,
                fast=True,
            )
        except JsmApiError as e:
            _raise_for_api_error(
                e,
                denied="The credential cannot search Jira issues",
                denied_row=CheckRowText(
                    summary="Account cannot search issues",
                    description=(
                        "Jira refused the issue search. (HTTP 403)\n"
                        "Give the token's account Browse Projects on the projects "
                        "to index."
                    ),
                ),
            )
        if sample is None or sample.issue is None:
            ids: str = ", ".join(sample.issue_ids) if sample else ""
            detail: str = (
                f" Jira's search matched {ids} but fetching them returned none."
                if ids
                else ""
            )
            raise ConnectorValidationError(
                "The indexing scope has no issue that this credential can read, "
                "so indexing would add no documents. If the scope has issues, "
                "give the token's account Browse Projects on the projects." + detail,
                summary="No issues in the selected scope",
                description=("The selected scope has no issue the account can read."),
            )
        issue: dict[str, Any] = sample.issue
        request_key: str = _issue_label(issue)
        fields: Any = issue.get("fields")
        if not isinstance(fields, dict) or "summary" not in fields:
            raise InsufficientPermissionsError(
                f"Jira returned the request {request_key} without its fields, so "
                "requests would index without content.",
                summary=f"Request {request_key} came back without its content",
                description=(
                    "Requests would index empty.\n"
                    "Give the token's account access to the issue security levels."
                ),
            )
        project: Any = fields.get("project")
        project_key: Any = project.get("key") if isinstance(project, dict) else None
        try:
            comments = gateway.list_request_comments(
                request_key=request_key, start=0, limit=1, fast=True
            )
            # The attachment probe runs only when indexing reads
            # attachments: its endpoint can refuse a token that indexes
            # requests without attachments.
            attachments = (
                gateway.list_request_attachments(
                    request_key=request_key, start=0, limit=1, fast=True
                )
                if config.include_attachments
                else None
            )
        except JsmApiError as e:
            _raise_for_api_error(
                e,
                denied=(
                    "The credential cannot read the comments and attachments of "
                    "a request"
                ),
                denied_row=CheckRowText(
                    summary="Account cannot read request content",
                    description=(
                        "Jira refused the request's comments or attachments. "
                        "(HTTP 403)\nGive the token's account agent or customer "
                        "access to the requests."
                    ),
                ),
            )
        advisories: list[CheckAdvisory] = []
        desk_id: str | None = None
        try:
            desk_id = _desk_id_for_project(
                gateway, str(project_key) if project_key else None
            )
        except JsmApiError:
            advisories.append(
                CheckAdvisory(
                    message=(
                        "Onyx could not list the service desks, so the request's "
                        "request types went unverified."
                    )
                )
            )
        if desk_id is not None:
            try:
                gateway.list_request_types(service_desk_id=desk_id, fast=True)
            except JsmApiError:
                advisories.append(
                    CheckAdvisory(
                        message=(
                            "Jira refused the service desk's request types, so "
                            "they went unverified."
                        )
                    )
                )
        elif project_key:
            advisories.append(
                CheckAdvisory(
                    message=(
                        f"No service desk was found for project {project_key}, "
                        "so its request types went unverified."
                    )
                )
            )
        counts = counted(len(comments.comments), "comment", "comments")
        if attachments is not None:
            counts += ", " + counted(
                len(attachments.attachments), "attachment", "attachments"
            )
        return CheckOutput(
            summary=fit_summary("Read request ", request_key),
            description=counts,
            advisories=advisories,
        )


def build_jsm_indexing_checks() -> list[CapabilityCheck]:
    return [
        _JsmSignInCheck(),
        _JsmDesksCheck(),
        _JsmProjectCheck(),
        _JqlQueryCheck(),
        _JsmRequestContentCheck(),
    ]
