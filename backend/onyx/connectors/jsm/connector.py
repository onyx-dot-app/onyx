import copy
import json
import time
from collections.abc import Callable, Iterable, Iterator
from datetime import timedelta
from typing import Any

from more_itertools import chunked
from typing_extensions import override

from onyx.configs.app_configs import (
    INDEX_BATCH_SIZE,
    JIRA_CONNECTOR_LABELS_TO_SKIP,
    JIRA_CONNECTOR_MAX_TICKET_SIZE,
    JIRA_SLIM_PAGE_SIZE,
)
from onyx.configs.constants import DocumentSource
from onyx.connectors.credentials_provider import OnyxStaticCredentialsProvider
from onyx.connectors.cross_connector_utils.miscellaneous_utils import (
    is_atlassian_date_error,
    time_str_to_utc,
)
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    InsufficientPermissionsError,
    UnexpectedValidationError,
)
from onyx.connectors.interfaces import (
    CheckpointedConnector,
    CheckpointOutput,
    GenerateSlimDocumentOutput,
    SecondsSinceUnixEpoch,
    SlimConnector,
)
from onyx.connectors.jira.utils import (
    best_effort_basic_expert_info,
    build_jira_url,
    get_issue_field,
    get_named_field,
    rich_text,
)
from onyx.connectors.jsm.source_operations import (
    JsmApiError,
    JsmSourceOperations,
)
from onyx.connectors.jsm.utils import (
    format_attachment_lines,
    get_all_request_attachments,
    get_all_request_comments,
    get_jsm_comment_strs,
)
from onyx.connectors.models import (
    ConnectorCheckpoint,
    ConnectorFailure,
    ConnectorMissingCredentialError,
    Document,
    DocumentFailure,
    HierarchyNode,
    SlimDocument,
    TextSection,
)
from onyx.indexing.indexing_heartbeat import IndexingHeartbeatInterface
from onyx.utils.logger import setup_logger

logger = setup_logger()

ONE_HOUR = 3600

_JSM_FULL_PAGE_SIZE = 50

_FIELD_REPORTER = "reporter"
_FIELD_ASSIGNEE = "assignee"
_FIELD_PRIORITY = "priority"
_FIELD_STATUS = "status"
_FIELD_RESOLUTION = "resolution"
_FIELD_LABELS = "labels"
_FIELD_KEY = "key"
_FIELD_CREATED = "created"
_FIELD_DUEDATE = "duedate"
_FIELD_ISSUETYPE = "issuetype"
_FIELD_PARENT = "parent"
_FIELD_ASSIGNEE_EMAIL = "assignee_email"
_FIELD_REPORTER_EMAIL = "reporter_email"
_FIELD_PROJECT = "project"
_FIELD_PROJECT_NAME = "project_name"
_FIELD_UPDATED = "updated"
_FIELD_RESOLUTION_DATE = "resolutiondate"
_FIELD_RESOLUTION_DATE_KEY = "resolution_date"

# A raw issue as the Jira REST API returns it.
JiraIssue = dict[str, Any]


def _issue_key(issue: JiraIssue) -> str:
    return str(issue[_FIELD_KEY])


def _perform_jsm_search(
    source_operations: JsmSourceOperations,
    jql: str,
    start: int,
    max_results: int,
    fields: str | None = None,
    all_issue_ids: list[list[str]] | None = None,
    checkpoint_callback: (
        Callable[[Iterator[list[str]], str | None], None] | None
    ) = None,
    next_page_token: str | None = None,
    ids_done: bool = False,
) -> Iterable[JiraIssue]:
    """The same shape as the Jira connector's ``_perform_jql_search``:

    Cloud (enhanced JQL search + bulk fetch) returns an iterable of issues
    of length 0 < len(issues) <= max_results and calls
    ``checkpoint_callback`` once per page of ids.

    Server / Data Center (v2 JQL search) pages by offset.
    """
    if source_operations.is_cloud():
        if all_issue_ids is None:
            raise ValueError("all_issue_ids is required for v3")
        return _perform_jsm_search_v3(
            source_operations,
            jql,
            max_results,
            all_issue_ids,
            fields=fields,
            checkpoint_callback=checkpoint_callback,
            next_page_token=next_page_token,
            ids_done=ids_done,
        )
    return _perform_jsm_search_v2(source_operations, jql, start, max_results, fields)


def _perform_jsm_search_v3(
    source_operations: JsmSourceOperations,
    jql: str,
    max_results: int,
    all_issue_ids: list[list[str]],
    fields: str | None = None,
    checkpoint_callback: (
        Callable[[Iterator[list[str]], str | None], None] | None
    ) = None,
    next_page_token: str | None = None,
    ids_done: bool = False,
) -> Iterable[JiraIssue]:
    if not ids_done:
        try:
            page = source_operations.search_issue_ids(
                jql=jql, next_page_token=next_page_token
            )
        except JsmApiError as e:
            _handle_jsm_search_error(e, jql)
            raise
        if checkpoint_callback is not None:
            checkpoint_callback(
                chunked(page.issue_ids, max_results), page.next_page_token
            )

    if all_issue_ids:
        yield from source_operations.bulk_fetch_issues(
            issue_ids=all_issue_ids.pop(), fields=fields
        )


def _perform_jsm_search_v2(
    source_operations: JsmSourceOperations,
    jql: str,
    start: int,
    max_results: int,
    fields: str | None = None,
) -> Iterable[JiraIssue]:
    try:
        issues: list[JiraIssue] = source_operations.search_issues(
            jql=jql, start_at=start, max_results=max_results, fields=fields
        )
    except JsmApiError as e:
        _handle_jsm_search_error(e, jql)
        raise

    yield from issues


def _handle_jsm_search_error(e: JsmApiError, jql: str) -> None:
    """Maps a search error onto the validation-exception family.

    Raises:
        ConnectorValidationError: For HTTP 400 errors (invalid JQL or project)
        CredentialExpiredError: For HTTP 401 errors
        InsufficientPermissionsError: For HTTP 403 errors
        JsmApiError: Re-raises the original error for other status codes
    """
    error_text: str = e.body or ""
    error_payload: Any
    try:
        error_payload = json.loads(error_text)
    except ValueError:
        error_payload = None
    error_messages: Any = (
        error_payload.get("errorMessages", [])
        if isinstance(error_payload, dict)
        else []
    )
    if error_messages:
        error_text = (
            "; ".join(error_messages)
            if isinstance(error_messages, list)
            else str(error_messages)
        )
    elif error_payload is not None:
        error_text = str(error_payload)

    if e.status_code == 400:
        if "does not exist for the field 'project'" in error_text:
            raise ConnectorValidationError(
                f"The specified Jira project does not exist or you don't have "
                f"access to it. JQL query: {jql}. Error: {error_text}"
            )
        raise ConnectorValidationError(
            f"Invalid JQL query. JQL: {jql}. Error: {error_text}"
        )
    if e.status_code == 401:
        raise CredentialExpiredError(
            "Jira credentials are expired or invalid (HTTP 401)."
        )
    if e.status_code == 403:
        raise InsufficientPermissionsError(
            f"Insufficient permissions to execute JQL query. JQL: {jql}"
        )

    raise e


def build_jql_query(
    *,
    project_key: str | None,
    jql_query: str | None,
    start: SecondsSinceUnixEpoch,
    end: SecondsSinceUnixEpoch,
) -> str:
    """JQL for the configured project/query plus the poll window.

    Unquoted epoch-ms so Jira does not reinterpret naive datetimes in the
    API user's profile timezone.
    https://support.atlassian.com/jira-software-cloud/docs/jql-fields/#Updated
    """
    time_jql: str = f"updated >= {int(start * 1000)} AND updated <= {int(end * 1000)}"
    return scope_jql(project_key=project_key, jql_query=jql_query, clause=time_jql)


def scope_jql(*, project_key: str | None, jql_query: str | None, clause: str) -> str:
    """JQL that limits ``clause`` to the configured project or query."""
    if jql_query:
        return f"({jql_query}) AND {clause}"
    if project_key:
        return f'project = "{project_key}" AND {clause}'
    return clause


def process_jsm_issue(
    jsm_base_url: str,
    issue: JiraIssue,
    comment_strs: list[str],
    attachment_lines: list[str],
    labels_to_skip: set[str] | None = None,
) -> Document | None:
    """Builds a Document from a JSM request.

    ``comment_strs`` and ``attachment_lines`` come from servicedeskapi
    (not from the issue's Jira comment field), so they are passed in
    rather than extracted here.
    """
    issue_key: str = _issue_key(issue)
    issue_labels: list[str] = get_issue_field(issue, _FIELD_LABELS) or []
    if labels_to_skip:
        if any(label in issue_labels for label in labels_to_skip):
            logger.info(
                "Skipping %s because it has a label to skip. Found labels: %s. "
                "Labels to skip: %s.",
                issue_key,
                issue_labels,
                labels_to_skip,
            )
            return None

    description: str = rich_text(get_issue_field(issue, "description"))

    ticket_content = (
        f"{description}\n"
        + "\n".join([f"Comment: {comment}" for comment in comment_strs if comment])
        + ("\n" + "\n".join(attachment_lines) if attachment_lines else "")
    )

    if len(ticket_content.encode("utf-8")) > JIRA_CONNECTOR_MAX_TICKET_SIZE:
        logger.info(
            "Skipping %s because it exceeds the maximum size of %s bytes.",
            issue_key,
            JIRA_CONNECTOR_MAX_TICKET_SIZE,
        )
        return None

    page_url = build_jira_url(jsm_base_url, issue_key)

    metadata_dict: dict[str, str | list[str]] = {}
    people = set()

    creator: Any = get_issue_field(issue, _FIELD_REPORTER)
    if creator is not None and (
        basic_expert_info := best_effort_basic_expert_info(creator)
    ):
        people.add(basic_expert_info)
        metadata_dict[_FIELD_REPORTER] = basic_expert_info.get_semantic_name()
        if email := basic_expert_info.get_email():
            metadata_dict[_FIELD_REPORTER_EMAIL] = email

    assignee: Any = get_issue_field(issue, _FIELD_ASSIGNEE)
    if assignee is not None and (
        basic_expert_info := best_effort_basic_expert_info(assignee)
    ):
        people.add(basic_expert_info)
        metadata_dict[_FIELD_ASSIGNEE] = basic_expert_info.get_semantic_name()
        if email := basic_expert_info.get_email():
            metadata_dict[_FIELD_ASSIGNEE_EMAIL] = email

    metadata_dict[_FIELD_KEY] = issue_key
    if priority := get_named_field(issue, _FIELD_PRIORITY):
        metadata_dict[_FIELD_PRIORITY] = priority
    if status := get_named_field(issue, _FIELD_STATUS):
        metadata_dict[_FIELD_STATUS] = status
    if resolution := get_named_field(issue, _FIELD_RESOLUTION):
        metadata_dict[_FIELD_RESOLUTION] = resolution
    if issue_labels:
        metadata_dict[_FIELD_LABELS] = issue_labels
    if created := get_issue_field(issue, _FIELD_CREATED):
        metadata_dict[_FIELD_CREATED] = created
    if updated := get_issue_field(issue, _FIELD_UPDATED):
        metadata_dict[_FIELD_UPDATED] = updated
    if duedate := get_issue_field(issue, _FIELD_DUEDATE):
        metadata_dict[_FIELD_DUEDATE] = duedate
    if issuetype := get_named_field(issue, _FIELD_ISSUETYPE):
        metadata_dict[_FIELD_ISSUETYPE] = issuetype
    if resolutiondate := get_issue_field(issue, _FIELD_RESOLUTION_DATE):
        metadata_dict[_FIELD_RESOLUTION_DATE_KEY] = resolutiondate

    parent: Any = get_issue_field(issue, _FIELD_PARENT)
    if parent is not None:
        metadata_dict[_FIELD_PARENT] = parent[_FIELD_KEY]

    project: Any = get_issue_field(issue, _FIELD_PROJECT)
    if project is not None:
        metadata_dict[_FIELD_PROJECT_NAME] = project["name"]
        metadata_dict[_FIELD_PROJECT] = project[_FIELD_KEY]
    else:
        logger.error("Project should exist but does not for %s", issue_key)

    summary: Any = get_issue_field(issue, "summary")
    return Document(
        id=page_url,
        sections=[TextSection(link=page_url, text=ticket_content)],
        source=DocumentSource.JSM,
        semantic_identifier=f"{issue_key}: {summary}",
        title=f"{issue_key} {summary}",
        doc_updated_at=time_str_to_utc(get_issue_field(issue, _FIELD_UPDATED)),
        doc_created_at=time_str_to_utc(get_issue_field(issue, _FIELD_CREATED)),
        primary_owners=list(people) or None,
        metadata=metadata_dict,
    )


class JsmConnectorCheckpoint(ConnectorCheckpoint):
    all_issue_ids: list[list[str]] = []
    ids_done: bool = False
    cursor: str | None = None
    # Deprecated: used for v2 endpoint (Server / Data Center).
    offset: int | None = None


def make_checkpoint_callback(
    checkpoint: JsmConnectorCheckpoint,
) -> Callable[[Iterator[list[str]], str | None], None]:
    def checkpoint_callback(
        issue_ids: Iterator[list[str]], page_token: str | None
    ) -> None:
        for id_batch in issue_ids:
            checkpoint.all_issue_ids.append(id_batch)
        checkpoint.cursor = page_token
        # page_token starts out as None and is only None once we've fetched
        # all the issue ids.
        checkpoint.ids_done = page_token is None

    return checkpoint_callback


class JSMConnector(
    CheckpointedConnector[JsmConnectorCheckpoint],
    SlimConnector,
):
    slim_listing_honors_indexing_start = True

    def __init__(
        self,
        jsm_base_url: str,
        project_key: str | None = None,
        comment_email_blacklist: list[str] | None = None,
        batch_size: int = INDEX_BATCH_SIZE,
        labels_to_skip: list[str] = JIRA_CONNECTOR_LABELS_TO_SKIP,
        jql_query: str | None = None,
        scoped_token: bool = False,
        include_attachments: bool = False,
    ) -> None:
        self.batch_size = batch_size
        self.jsm_base = jsm_base_url.rstrip("/")
        self.jsm_project = (project_key or "").strip() or None
        self._comment_email_blacklist = comment_email_blacklist or []
        self.labels_to_skip = set(labels_to_skip)
        self.jql_query = (jql_query or "").strip() or None
        self.scoped_token = scoped_token
        self.include_attachments = include_attachments
        self._source_operations: JsmSourceOperations | None = None

    @property
    def comment_email_blacklist(self) -> tuple:
        return tuple(email.strip() for email in self._comment_email_blacklist)

    @property
    def source_operations(self) -> JsmSourceOperations:
        if self._source_operations is None:
            raise ConnectorMissingCredentialError("Jira Service Management")
        return self._source_operations

    def load_credentials(self, credentials: dict[str, Any]) -> dict[str, Any] | None:
        self._source_operations = JsmSourceOperations(
            credentials_provider=OnyxStaticCredentialsProvider(
                None, DocumentSource.JSM.value, credentials
            ),
            connector_specific_config={
                "jsm_base_url": self.jsm_base,
                "scoped_token": self.scoped_token,
            },
        )
        return None

    def _get_jql_query(
        self, start: SecondsSinceUnixEpoch, end: SecondsSinceUnixEpoch
    ) -> str | None:
        """The sync's JQL, or None when no project key and no JQL is
        configured and no service desk is visible: the indexing scope is
        empty, and Jira cannot express it as a project list."""
        time_jql: str = (
            f"updated >= {int(start * 1000)} AND updated <= {int(end * 1000)}"
        )
        if self.jql_query:
            return f"({self.jql_query}) AND {time_jql}"
        if self.jsm_project:
            return f'project = "{self.jsm_project}" AND {time_jql}'
        # No project key configured: use every service desk's project.
        project_keys: list[str] = (
            self.source_operations.list_service_desk_project_keys()
        )
        if not project_keys:
            logger.warning(
                "No service desks found for this JSM credential. Indexing no documents."
            )
            return None
        if len(project_keys) == 1:
            return f'project = "{project_keys[0]}" AND {time_jql}'
        quoted = ", ".join(f'"{k}"' for k in project_keys)
        return f"project in ({quoted}) AND {time_jql}"

    def load_from_checkpoint(
        self,
        start: SecondsSinceUnixEpoch,
        end: SecondsSinceUnixEpoch,
        checkpoint: JsmConnectorCheckpoint,
    ) -> CheckpointOutput[JsmConnectorCheckpoint]:
        return self._load_with_date_retry(start, end, checkpoint)

    def _load_with_date_retry(
        self,
        start: SecondsSinceUnixEpoch,
        end: SecondsSinceUnixEpoch,
        checkpoint: JsmConnectorCheckpoint,
    ) -> CheckpointOutput[JsmConnectorCheckpoint]:
        """Retries once with the window start one hour earlier when Jira
        rejects the date of the time filter. A second date rejection
        propagates: shifting the window again cannot fix a query Jira
        rejects twice."""
        shifted: bool = False
        while True:
            jql: str | None = self._get_jql_query(start, end)
            if jql is None:
                # No project key, no JQL, and no service desk visible: the
                # scope is empty, and the checkpoint completes without a search.
                new_checkpoint = copy.deepcopy(checkpoint)
                new_checkpoint.all_issue_ids = []
                new_checkpoint.cursor = None
                new_checkpoint.ids_done = True
                new_checkpoint.offset = 0
                new_checkpoint.has_more = False
                return new_checkpoint
            output: CheckpointOutput[JsmConnectorCheckpoint] = (
                self._load_from_checkpoint(jql, checkpoint)
            )
            try:
                first_item: Document | HierarchyNode | ConnectorFailure = next(output)
            except StopIteration as stop:
                return stop.value
            except Exception as e:
                if not is_atlassian_date_error(e) or shifted:
                    raise
                shifted = True
                start -= ONE_HOUR
                continue
            yield first_item
            return (yield from output)

    def _load_from_checkpoint(
        self, jql: str, checkpoint: JsmConnectorCheckpoint
    ) -> CheckpointOutput[JsmConnectorCheckpoint]:
        starting_offset = checkpoint.offset or 0
        current_offset = starting_offset
        new_checkpoint = copy.deepcopy(checkpoint)

        checkpoint_callback = make_checkpoint_callback(new_checkpoint)

        for issue in _perform_jsm_search(
            source_operations=self.source_operations,
            jql=jql,
            start=current_offset,
            max_results=_JSM_FULL_PAGE_SIZE,
            all_issue_ids=new_checkpoint.all_issue_ids,
            checkpoint_callback=checkpoint_callback,
            next_page_token=new_checkpoint.cursor,
            ids_done=new_checkpoint.ids_done,
        ):
            issue_key = _issue_key(issue)
            try:
                yield from self._issue_to_items(issue)
            except Exception as e:
                yield ConnectorFailure(
                    failed_document=DocumentFailure(
                        document_id=build_jira_url(self.jsm_base, issue_key),
                        document_link=build_jira_url(self.jsm_base, issue_key),
                    ),
                    failure_message=f"Failed to process Jira issue: {str(e)}",
                    exception=e,
                )

            current_offset += 1

        self.update_checkpoint_for_next_run(
            new_checkpoint, current_offset, starting_offset, _JSM_FULL_PAGE_SIZE
        )

        return new_checkpoint

    def _issue_to_items(self, issue: JiraIssue) -> Iterator[Document]:
        """Fetches the request's servicedeskapi comments and attachments,
        then builds the document. Yields no document when the issue is
        skipped (label or size)."""
        issue_key = _issue_key(issue)
        gateway = self.source_operations

        # A fetch error propagates: the caller turns it into a per-issue
        # ConnectorFailure, so a broken request is reported instead of
        # silently indexed without its comments.
        comments = get_all_request_comments(
            fetch_page=gateway.list_request_comments,
            request_key=issue_key,
        )
        comment_strs: list[str] = get_jsm_comment_strs(
            comments, comment_email_blacklist=self.comment_email_blacklist
        )
        attachment_lines: list[str] = []
        if self.include_attachments:
            attachments = get_all_request_attachments(
                fetch_page=gateway.list_request_attachments,
                request_key=issue_key,
            )
            attachment_lines = format_attachment_lines(attachments)

        if document := process_jsm_issue(
            jsm_base_url=self.jsm_base,
            issue=issue,
            comment_strs=comment_strs,
            attachment_lines=attachment_lines,
            labels_to_skip=self.labels_to_skip,
        ):
            yield document

    def update_checkpoint_for_next_run(
        self,
        checkpoint: JsmConnectorCheckpoint,
        current_offset: int,
        starting_offset: int,
        page_size: int,
    ) -> None:
        if self.source_operations.is_cloud():
            checkpoint.has_more = (
                len(checkpoint.all_issue_ids) > 0 or not checkpoint.ids_done
            )
        else:
            checkpoint.offset = current_offset
            checkpoint.has_more = current_offset - starting_offset == page_size

    def retrieve_all_slim_docs(
        self,
        start: SecondsSinceUnixEpoch | None = None,
        end: SecondsSinceUnixEpoch | None = None,
        callback: IndexingHeartbeatInterface | None = None,  # noqa: ARG002
    ) -> GenerateSlimDocumentOutput:
        one_day = timedelta(hours=24).total_seconds()

        start = start or 0
        end = end or time.time() + one_day

        jql = self._get_jql_query(start, end)
        if jql is None:
            # No project key, no JQL, and no service desk visible: the
            # scope is empty and there are no documents to list.
            return
        checkpoint = self.build_dummy_checkpoint()
        checkpoint_callback = make_checkpoint_callback(checkpoint)
        prev_offset = 0
        current_offset = 0
        slim_doc_batch: list[SlimDocument | HierarchyNode] = []

        while checkpoint.has_more:
            for issue in _perform_jsm_search(
                source_operations=self.source_operations,
                jql=jql,
                start=current_offset,
                max_results=JIRA_SLIM_PAGE_SIZE,
                all_issue_ids=checkpoint.all_issue_ids,
                checkpoint_callback=checkpoint_callback,
                next_page_token=checkpoint.cursor,
                ids_done=checkpoint.ids_done,
            ):
                doc_id = build_jira_url(self.jsm_base, _issue_key(issue))
                created = get_issue_field(issue, _FIELD_CREATED)

                slim_doc_batch.append(
                    SlimDocument(
                        id=doc_id,
                        doc_created_at=time_str_to_utc(created) if created else None,
                    )
                )
                current_offset += 1
                if len(slim_doc_batch) >= JIRA_SLIM_PAGE_SIZE:
                    yield slim_doc_batch
                    slim_doc_batch = []
            self.update_checkpoint_for_next_run(
                checkpoint, current_offset, prev_offset, JIRA_SLIM_PAGE_SIZE
            )
            prev_offset = current_offset

        if slim_doc_batch:
            yield slim_doc_batch

    def validate_connector_settings(self) -> None:
        if self._source_operations is None:
            raise ConnectorMissingCredentialError("Jira Service Management")

        if self.jql_query:
            try:
                next(
                    iter(
                        _perform_jsm_search(
                            source_operations=self.source_operations,
                            jql=self.jql_query,
                            start=0,
                            max_results=1,
                            all_issue_ids=[],
                        )
                    ),
                    None,
                )
            except Exception as e:
                self._handle_jsm_connector_settings_error(e)

        elif self.jsm_project:
            try:
                self.source_operations.get_project(project_key=self.jsm_project)
            except Exception as e:
                self._handle_jsm_connector_settings_error(e)
        else:
            try:
                project_keys = self.source_operations.list_service_desk_project_keys()
                if not project_keys:
                    raise ConnectorValidationError(
                        "No service desks found for this JSM credential. "
                        "Configure a project key or verify the credential "
                        "can access service desks."
                    )
            except Exception as e:
                self._handle_jsm_connector_settings_error(e)

    def _handle_jsm_connector_settings_error(self, e: Exception) -> None:
        """Maps a validation error onto the validation-exception family."""
        status_code = e.status_code if isinstance(e, JsmApiError) else None
        logger.error(
            "JSM API error during validation: %s body=%s",
            e,
            e.body[:1000] if isinstance(e, JsmApiError) and e.body else None,
        )

        if isinstance(e, ConnectorValidationError):
            # The search already mapped its own API error onto this family.
            raise e

        if status_code == 401:
            raise CredentialExpiredError(
                "Jira credential appears to be expired or invalid (HTTP 401)."
            )
        if status_code == 403:
            raise InsufficientPermissionsError(
                "Your Jira token does not have sufficient permissions for "
                "this configuration (HTTP 403)."
            )
        if status_code == 429:
            raise ConnectorValidationError(
                "Validation failed due to Jira rate-limits being exceeded. "
                "Please try again later."
            )

        if not isinstance(e, JsmApiError) or e.body is None:
            raise UnexpectedValidationError(
                f"Unexpected Jira Service Management error during validation: {e}"
            )

        raise ConnectorValidationError(
            f"Validation failed due to a Jira Service Management error "
            f"(HTTP {status_code})."
        )

    @override
    def validate_checkpoint_json(self, checkpoint_json: str) -> JsmConnectorCheckpoint:
        return JsmConnectorCheckpoint.model_validate_json(checkpoint_json)

    @override
    def build_dummy_checkpoint(self) -> JsmConnectorCheckpoint:
        return JsmConnectorCheckpoint(
            has_more=True,
        )


if __name__ == "__main__":
    import os

    from onyx.connectors.load_all import load_all_from_connector

    connector = JSMConnector(
        jsm_base_url=os.environ["JSM_BASE_URL"],
        project_key=os.environ.get("JSM_PROJECT_KEY"),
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
