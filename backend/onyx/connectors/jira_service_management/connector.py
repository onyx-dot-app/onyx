import copy
import time
from collections.abc import Collection, Iterable
from typing import Any

from typing_extensions import override

from onyx.configs.app_configs import (
    INDEX_BATCH_SIZE,
    JIRA_CONNECTOR_LABELS_TO_SKIP,
)
from onyx.configs.constants import DocumentSource
from onyx.connectors.exceptions import ConnectorValidationError, ValidationError
from onyx.connectors.interfaces import CheckpointOutput, SecondsSinceUnixEpoch
from onyx.connectors.jira.connector import (
    JiraConnector,
    JiraConnectorCheckpoint,
    JiraIssue,
    _fails_the_whole_run,
    _issue_key,
    _parse_issue_key,
    _perform_jql_search,
    build_jql_query,
    process_jira_issue,
    scope_jql,
)
from onyx.connectors.jira.source_operations import is_cloud_gateway
from onyx.connectors.jira.utils import build_jira_url
from onyx.connectors.models import Document
from onyx.utils.logger import setup_logger

logger = setup_logger()

SERVICE_DESK_PROJECT_TYPE = "service_desk"
_CLOUD_DEFAULT_JSM_SCOPE = f'projectType = "{SERVICE_DESK_PROJECT_TYPE}"'
_CUSTOM_FIELD_PREFIX = "customfield_"
_JSM_DOCUMENT_ID_PREFIX = f"{DocumentSource.JIRA_SERVICE_MANAGEMENT.value}:"
_REQUEST_PARTICIPANTS_SCHEMA_TYPE = "com.atlassian.servicedesk:sd-request-participants"
_REQUEST_PARTICIPANTS_FIELD_NAME = "request participants"


def build_jsm_document_id(jira_base_url: str, issue_key: str) -> str:
    """Return the JSM-namespaced document ID for ``issue_key``.

    Keeps JSM documents distinct from ``JiraConnector`` documents when both
    connectors index the same Jira issue, while preserving the Jira browse URL
    as the document link.
    """
    return f"{_JSM_DOCUMENT_ID_PREFIX}{build_jira_url(jira_base_url, issue_key)}"


def parse_jsm_document_id(jira_base_url: str, document_id: str) -> str | None:
    """Extract the Jira issue key from a JSM document ID, or return None."""
    if not document_id.startswith(_JSM_DOCUMENT_ID_PREFIX):
        return None
    raw_url = document_id[len(_JSM_DOCUMENT_ID_PREFIX) :]
    return _parse_issue_key(jira_base_url, raw_url)


def resolve_request_participants_field_ids(
    fields_metadata: Iterable[dict[str, Any]],
) -> frozenset[str]:
    """Resolve Request Participants custom field IDs from Jira field metadata."""
    schema_matches: set[str] = set()
    name_matches: set[str] = set()
    for field in fields_metadata:
        if not isinstance(field, dict):
            continue
        field_id = field.get("id") or field.get("key")
        if not isinstance(field_id, str) or not field_id.startswith(
            _CUSTOM_FIELD_PREFIX
        ):
            continue
        schema = field.get("schema")
        if (
            isinstance(schema, dict)
            and schema.get("custom") == _REQUEST_PARTICIPANTS_SCHEMA_TYPE
        ):
            schema_matches.add(field_id)
            continue
        name = field.get("name")
        if (
            isinstance(name, str)
            and name.strip().lower() == _REQUEST_PARTICIPANTS_FIELD_NAME
        ):
            name_matches.add(field_id)
    return frozenset(schema_matches or name_matches)


def _participant_field_ids_from_issue_names(issue: JiraIssue) -> frozenset[str]:
    """Resolve Request Participants custom field IDs from an issue's ``names`` map."""
    names: Any = issue.get("names")
    if not isinstance(names, dict):
        return frozenset()
    return frozenset(
        field_id
        for field_id, label in names.items()
        if isinstance(field_id, str)
        and field_id.startswith(_CUSTOM_FIELD_PREFIX)
        and isinstance(label, str)
        and label.strip().lower() == _REQUEST_PARTICIPANTS_FIELD_NAME
    )


def scope_jsm_jql(
    *,
    project_key: str | None,
    jql_query: str | None,
    clause: str,
    default_scope_clause: str = _CLOUD_DEFAULT_JSM_SCOPE,
) -> str:
    """Return JQL that limits ``clause`` to the configured JSM project, custom
    JQL query, or all Jira Service Management projects.
    """
    return scope_jql(
        project_key=project_key,
        jql_query=jql_query,
        clause=clause,
        default_scope_clause=default_scope_clause,
    )


def build_jsm_jql_query(
    *,
    project_key: str | None,
    jql_query: str | None,
    start: SecondsSinceUnixEpoch,
    end: SecondsSinceUnixEpoch,
    default_scope_clause: str = _CLOUD_DEFAULT_JSM_SCOPE,
) -> str:
    """Return JQL for Jira Service Management tickets within the poll window."""
    return build_jql_query(
        project_key=project_key,
        jql_query=jql_query,
        start=start,
        end=end,
        default_scope_clause=default_scope_clause,
    )


def extract_jsm_metadata(
    issue: JiraIssue,
    request_participants_field_ids: Collection[str] | None = None,
) -> dict[str, str | list[str]]:
    """Extract Jira Service Management metadata from custom fields on an issue.

    Reads Customer Request Type, Service Desk ID, Organizations, Request
    Participants (identified strictly by resolved Jira field identity), and
    aggregated SLA breach status.
    """
    fields: Any = issue.get("fields")
    if not isinstance(fields, dict):
        return {}

    participant_field_ids: frozenset[str] = (
        frozenset(request_participants_field_ids)
        if request_participants_field_ids is not None
        else _participant_field_ids_from_issue_names(issue)
    )

    jsm_meta: dict[str, str | list[str]] = {}
    sla_seen = False
    sla_breached = False

    for field_key, field_value in fields.items():
        if not isinstance(field_key, str) or not field_key.startswith(
            _CUSTOM_FIELD_PREFIX
        ):
            continue

        if isinstance(field_value, dict):
            # JSM Customer Request Type object contains `requestType` and/or `_links` + `serviceDeskId`
            req_type = field_value.get("requestType")
            if isinstance(req_type, dict):
                req_name = req_type.get("name")
                if isinstance(req_name, str) and req_name:
                    jsm_meta["request_type"] = req_name
                sd_id = req_type.get("serviceDeskId") or field_value.get(
                    "serviceDeskId"
                )
                if sd_id is not None:
                    jsm_meta["service_desk_id"] = str(sd_id)

            # JSM SLA field object contains `ongoingCycle` or `completedCycles`.
            # A ticket can have multiple SLA fields; mark breached if any SLA is breached.
            ongoing_cycle = field_value.get("ongoingCycle")
            if isinstance(ongoing_cycle, dict) and "breached" in ongoing_cycle:
                sla_seen = True
                sla_breached = sla_breached or bool(ongoing_cycle.get("breached"))
            elif isinstance(field_value.get("completedCycles"), list):
                cycles = field_value["completedCycles"]
                if cycles and isinstance(cycles[-1], dict) and "breached" in cycles[-1]:
                    sla_seen = True
                    sla_breached = sla_breached or bool(cycles[-1].get("breached"))

        elif isinstance(field_value, list) and field_value:
            first_elem = field_value[0]
            if isinstance(first_elem, dict):
                if (
                    "_links" in first_elem
                    and "name" in first_elem
                    and "id" in first_elem
                ):
                    org_names = [
                        str(org["name"])
                        for org in field_value
                        if isinstance(org, dict) and org.get("name")
                    ]
                    if org_names:
                        jsm_meta["organizations"] = org_names
                elif field_key in participant_field_ids:
                    participants = [
                        str(p.get("displayName") or p.get("emailAddress"))
                        for p in field_value
                        if isinstance(p, dict)
                        and (p.get("displayName") or p.get("emailAddress"))
                    ]
                    if participants:
                        jsm_meta["request_participants"] = participants

    if sla_seen:
        jsm_meta["sla_breached"] = str(sla_breached)

    return jsm_meta


def process_jsm_issue(
    jira_base_url: str,
    issue: JiraIssue,
    comment_email_blacklist: tuple[str, ...] = (),
    labels_to_skip: set[str] | None = None,
    parent_hierarchy_raw_node_id: str | None = None,
    request_participants_field_ids: Collection[str] | None = None,
) -> Document | None:
    """Convert a Jira Service Management issue into an Onyx Document.

    Indexes oversized service desk tickets instead of skipping them, assigns a
    JSM-namespaced document ID while preserving the Jira issue browse URL as the
    section link, and attaches JSM-specific metadata fields.
    """
    doc = process_jira_issue(
        jira_base_url=jira_base_url,
        issue=issue,
        comment_email_blacklist=comment_email_blacklist,
        labels_to_skip=labels_to_skip,
        parent_hierarchy_raw_node_id=parent_hierarchy_raw_node_id,
        skip_oversized=False,
    )
    if doc is None:
        return None

    doc.id = build_jsm_document_id(jira_base_url, _issue_key(issue))
    doc.source = DocumentSource.JIRA_SERVICE_MANAGEMENT
    jsm_metadata = extract_jsm_metadata(
        issue,
        request_participants_field_ids=request_participants_field_ids,
    )
    if jsm_metadata:
        doc.metadata.update(jsm_metadata)
    return doc


class JiraServiceManagementConnector(JiraConnector):
    """Connector that indexes tickets from Jira Service Management projects."""

    source_type: DocumentSource = DocumentSource.JIRA_SERVICE_MANAGEMENT

    def __init__(
        self,
        jira_base_url: str,
        project_key: str | None = None,
        comment_email_blacklist: list[str] | None = None,
        batch_size: int = INDEX_BATCH_SIZE,
        labels_to_skip: list[str] = JIRA_CONNECTOR_LABELS_TO_SKIP,
        jql_query: str | None = None,
        scoped_token: bool = False,
    ) -> None:
        """Initialize the Jira Service Management connector."""
        super().__init__(
            jira_base_url=jira_base_url,
            project_key=project_key,
            comment_email_blacklist=comment_email_blacklist,
            batch_size=batch_size,
            labels_to_skip=labels_to_skip,
            jql_query=jql_query,
            scoped_token=scoped_token,
        )
        self._service_desk_project_keys: list[str] | None = None
        self._request_participants_field_ids: frozenset[str] | None = None

    @override
    def _build_document_id(self, issue_key: str) -> str:
        """Return the JSM-namespaced document ID for ``issue_key``."""
        return build_jsm_document_id(self.jira_base, issue_key)

    @override
    def _parse_document_id(self, document_id: str) -> str | None:
        """Extract the Jira issue key from a JSM document ID, or return None."""
        return parse_jsm_document_id(self.jira_base, document_id)

    @override
    def _invalid_document_id_message(self, document_id: str) -> str:
        """Return the failure message when ``reindex`` rejects ``document_id``."""
        return (
            f"'{document_id}' is not a Jira Service Management document ID of the form "
            f"{_JSM_DOCUMENT_ID_PREFIX}{self.jira_base}/browse/<ISSUE-KEY>"
        )

    def _get_request_participants_field_ids(self) -> frozenset[str]:
        """Resolve and cache the Request Participants custom field IDs from Jira."""
        if self._request_participants_field_ids is None:
            try:
                fields_metadata = self.source_operations.list_fields()
                self._request_participants_field_ids = (
                    resolve_request_participants_field_ids(fields_metadata)
                )
            except Exception as e:
                if _fails_the_whole_run(e):
                    raise
                logger.warning(
                    "Could not fetch Jira field metadata to resolve Request Participants: %s",
                    e,
                )
                self._request_participants_field_ids = frozenset()
        return self._request_participants_field_ids

    def _resolve_service_desk_project_keys(self) -> list[str]:
        """Return sorted Service Desk project keys on Jira Server / Data Center.

        Resolves missing ``projectTypeKey`` values via ``get_project`` and raises
        ``ConnectorValidationError`` when a project's type cannot be determined
        or when no ``service_desk`` project exists.
        """
        if self._service_desk_project_keys is None:
            try:
                projects = self.source_operations.list_projects()
            except ValidationError:
                raise
            except Exception as e:
                self._handle_jira_connector_settings_error(e)
                raise

            resolved_keys: list[str] = []
            for p in projects:
                if not isinstance(p, dict) or not p.get("key"):
                    continue
                key = str(p["key"])
                project_type = p.get("projectTypeKey")
                if project_type is None:
                    try:
                        detail = self.source_operations.get_project(project_key=key)
                        project_type = (
                            detail.get("projectTypeKey")
                            if isinstance(detail, dict)
                            else None
                        )
                    except ValidationError:
                        raise
                    except Exception as e:
                        self._handle_jira_connector_settings_error(e)
                        raise
                if not isinstance(project_type, str) or not project_type:
                    raise ConnectorValidationError(
                        f"Could not determine projectTypeKey for Jira project '{key}'. "
                        "Configure a specific project_key or custom jql_query."
                    )
                if project_type == SERVICE_DESK_PROJECT_TYPE:
                    resolved_keys.append(key)
            self._service_desk_project_keys = sorted(resolved_keys)

        if not self._service_desk_project_keys:
            raise ConnectorValidationError(
                "No Jira Service Management (service_desk) projects found on this Jira instance."
            )
        return self._service_desk_project_keys

    def _get_default_scope_clause(self) -> str:
        """Return the default JQL scope clause when neither ``project_key`` nor
        ``jql_query`` is set.

        Jira Cloud supports ``projectType = "service_desk"`` directly in JQL.
        Jira Server / Data Center resolves Service Desk project keys through the
        Projects REST API.
        """
        if self._source_operations is None or is_cloud_gateway(self.source_operations):
            return _CLOUD_DEFAULT_JSM_SCOPE

        quoted_keys = ", ".join(
            f'"{k}"' for k in self._resolve_service_desk_project_keys()
        )
        return f"project in ({quoted_keys})"

    @override
    def _load_from_checkpoint(
        self,
        jql: str,
        checkpoint: JiraConnectorCheckpoint,
        include_permissions: bool,
    ) -> CheckpointOutput[JiraConnectorCheckpoint]:
        """Resume checkpointed indexing, restarting Server/DC offset pagination
        if the resolved Service Desk project scope changed since the saved page.
        """
        effective_checkpoint = checkpoint
        active_scope: str | None = None
        if (
            not self.jira_project
            and not self.jql_query
            and not is_cloud_gateway(self.source_operations)
        ):
            active_scope = self._get_default_scope_clause()
            if checkpoint.offset and checkpoint.scope_clause != active_scope:
                logger.warning(
                    "JSM Server/DC Service Desk scope changed from %r to %r across "
                    "checkpointed runs; restarting offset pagination from 0.",
                    checkpoint.scope_clause,
                    active_scope,
                )
                effective_checkpoint = copy.deepcopy(checkpoint)
                effective_checkpoint.offset = 0

        next_checkpoint = yield from super()._load_from_checkpoint(
            jql, effective_checkpoint, include_permissions
        )
        if active_scope is not None:
            next_checkpoint.scope_clause = active_scope
        return next_checkpoint

    @override
    def _fetch_issues_by_key(
        self, issue_keys: list[str]
    ) -> tuple[list[JiraIssue], dict[str, Exception]]:
        """Resolve the default Service Desk scope before batched key fetches so
        missing-scope errors fail the reindex run instead of each document.
        """
        if not self.jira_project and not self.jql_query:
            self._get_default_scope_clause()
        return super()._fetch_issues_by_key(issue_keys)

    @override
    def _get_jql_query(
        self, start: SecondsSinceUnixEpoch, end: SecondsSinceUnixEpoch
    ) -> str:
        """Build the poll-window JQL query scoped to Service Desk projects."""
        default_clause = (
            _CLOUD_DEFAULT_JSM_SCOPE
            if (self.jira_project or self.jql_query)
            else self._get_default_scope_clause()
        )
        return build_jsm_jql_query(
            project_key=self.jira_project,
            jql_query=self.jql_query,
            start=start,
            end=end,
            default_scope_clause=default_clause,
        )

    @override
    def _search_issues_by_key(self, issue_keys: list[str]) -> list[JiraIssue]:
        """Fetch issues matching ``issue_keys`` within the configured JSM scope."""
        keys_jql: str = "key in (%s)" % ", ".join(f'"{key}"' for key in issue_keys)
        default_clause = (
            _CLOUD_DEFAULT_JSM_SCOPE
            if (self.jira_project or self.jql_query)
            else self._get_default_scope_clause()
        )
        return list(
            self._search_all_issues(
                scope_jsm_jql(
                    project_key=self.jira_project,
                    jql_query=self.jql_query,
                    clause=keys_jql,
                    default_scope_clause=default_clause,
                )
            )
        )

    @override
    def _process_issue(
        self,
        issue: JiraIssue,
        parent_hierarchy_raw_node_id: str | None,
    ) -> Document | None:
        """Convert one JSM issue into an Onyx Document with JSM metadata."""
        participant_field_ids = (
            self._get_request_participants_field_ids()
            if self._source_operations is not None
            else None
        )
        return process_jsm_issue(
            jira_base_url=self.jira_base,
            issue=issue,
            comment_email_blacklist=self.comment_email_blacklist,
            labels_to_skip=self.labels_to_skip,
            parent_hierarchy_raw_node_id=parent_hierarchy_raw_node_id,
            request_participants_field_ids=participant_field_ids,
        )

    @override
    def validate_connector_settings(self) -> None:
        """Validate JSM credentials and project or JQL scope against Jira."""
        if self._source_operations is None:
            super().validate_connector_settings()
            return

        if self.jql_query:
            try:
                next(
                    iter(
                        _perform_jql_search(
                            source_operations=self.source_operations,
                            jql=self.jql_query,
                            start=0,
                            max_results=1,
                            all_issue_ids=[],
                        )
                    ),
                    None,
                )
            except ValidationError:
                raise
            except Exception as e:
                self._handle_jira_connector_settings_error(e)
        elif self.jira_project:
            try:
                project = self.source_operations.get_project(
                    project_key=self.jira_project
                )
            except ValidationError:
                raise
            except Exception as e:
                self._handle_jira_connector_settings_error(e)
                return

            project_type = project.get("projectTypeKey")
            if project_type != SERVICE_DESK_PROJECT_TYPE:
                raise ConnectorValidationError(
                    f"Project '{self.jira_project}' has projectTypeKey '{project_type}', "
                    f"expected '{SERVICE_DESK_PROJECT_TYPE}' for Jira Service Management."
                )
        else:
            if is_cloud_gateway(self.source_operations):
                try:
                    self.source_operations.list_projects()
                except ValidationError:
                    raise
                except Exception as e:
                    self._handle_jira_connector_settings_error(e)
            else:
                self._resolve_service_desk_project_keys()


if __name__ == "__main__":
    import os

    from onyx.connectors.load_all import load_all_from_connector
    from onyx.utils.variable_functionality import global_version

    global_version.set_ee()

    connector = JiraServiceManagementConnector(
        jira_base_url=os.environ["JIRA_BASE_URL"],
        project_key=os.environ.get("JIRA_PROJECT_KEY"),
        comment_email_blacklist=[],
    )

    connector.load_credentials(
        {
            "jira_user_email": os.environ["JIRA_USER_EMAIL"],
            "jira_api_token": os.environ["JIRA_API_TOKEN"],
        }
    )

    start = 0
    end = time.time()

    for doc in load_all_from_connector(
        connector=connector,
        start=start,
        end=end,
    ).documents:
        print(doc)
